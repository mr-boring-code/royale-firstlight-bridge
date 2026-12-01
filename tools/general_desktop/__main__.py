"""Chinese Windows desktop launcher for this computer's General installation."""

import logging
import msvcrt
import subprocess
import sys
import tkinter as tk
from collections.abc import Iterable, Sequence
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import messagebox, ttk
from typing import Any
from unittest.mock import patch

import numpy as np

from clashroyalebuildabot.game.cards import Card

STATE_DIR = Path(__file__).resolve().parents[2] / "debug" / "general-desktop"
STATE_DIR.mkdir(parents=True, exist_ok=True)
LOG_PATH = STATE_DIR / "general.log"

# pythonw has no stdio. Send child diagnostics to the local log and keep
# console-subsystem programs such as adb.exe from opening command windows.
if sys.stderr is None:
    sys.stderr = (STATE_DIR / "child-process.log").open(
        "a", encoding="utf-8", buffering=1
    )
    sys.stdout = sys.stderr

_Popen = subprocess.Popen


class HiddenPopen(_Popen):
    def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        kwargs["creationflags"] = (
            kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        )
        if kwargs.get("stderr") is None and sys.executable.lower().endswith(
            "pythonw.exe"
        ):
            kwargs["stderr"] = sys.stderr
        super().__init__(*args, **kwargs)


try:
    import cv2
    from loguru import logger

    from .deck import DeckError, card_name, parse_link, validated_settings
    from .runtime import (
        DECK_READABLE_PHASES,
        Runtime,
        base_settings,
        check_offline,
    )
except Exception as error:
    if __name__ == "__main__":
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "General 无法打开", f"无法加载本机运行环境。\n{error}"
        )
        root.destroy()
    raise


STATUS = {
    "loading": ("正在加载 General", "正在验证本机 CUDA 模型。"),
    "connecting": ("正在准备 MuMu 12L", "正在连接专用 ADB 并打开游戏。"),
    "waiting": ("正在等候游戏大厅", "请留在显示 Battle 按钮的游戏大厅。"),
    "ready": (
        "已就绪，去游戏里点 Battle",
        "开战前，请确认游戏里的出战卡组与下方八张牌相同。",
    ),
    "matching": (
        "已离开大厅",
        "若正在换牌，请打开游戏里的卡组页，再点「读取游戏卡组」。",
    ),
    "reading_deck": (
        "正在核对游戏卡组",
        "保持八张牌完整显示。确认应用前，General 暂停出牌。",
    ),
    "spectating": (
        "检测到已有对局，仅显示画面",
        "请自行结束当前对局，回到大厅后再开始。",
    ),
    "playing": ("General 正在对局", "随时可点「停止 General」。"),
    "finished": ("已识别结算，General 已停止", "右侧保留最后的结算画面。"),
    "finished_existing": (
        "已有对局已结算",
        "右侧保留结算画面。回到大厅后，可点「重新准备」。",
    ),
    "lobby_after": (
        "已回到大厅，General 已停止",
        "下次开战前，先点「重新准备」。",
    ),
    "stopped": ("General 已停止", "需要继续时，点「重新准备」。"),
    "error": ("General 遇到错误", "详细信息见下方提示及运行日志。"),
    "closing": ("正在退出", "正在关闭 General 和本窗口启动的组件。"),
}

ACTIVE_PHASES = {
    "loading",
    "connecting",
    "waiting",
    "ready",
    "matching",
    "reading_deck",
    "spectating",
    "playing",
}
IDLE_PHASES = {
    "stopped",
    "finished",
    "finished_existing",
    "lobby_after",
    "error",
}
BG, PANEL, DARK = "#f1f4f8", "#ffffff", "#151f2e"
INK, MUTED, BLUE = "#152238", "#42536d", "#164cb0"


class GeneralWindow:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.events = SimpleQueue()
        self.frame = None
        self.drawn_frame = None
        self.drawn_size = None
        self.photo = None
        self.runtime = None
        self.catalog = None
        self.cards = []
        self.applying = False
        self.stopping = False
        self.closing = False
        self.phase = "loading"
        self.title = tk.StringVar()
        self.detail = tk.StringVar()
        self.notice = tk.StringVar()
        self.make_widgets()
        self.set_phase("loading")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self.tick)

    def make_widgets(self) -> None:
        root = self.root
        root.title("General · 桌面启动器")
        root.geometry("900x640")
        root.minsize(720, 550)
        root.configure(bg=BG, padx=22, pady=20)
        root.option_add("*Font", ("Microsoft YaHei UI", 10))
        root.grid_rowconfigure(0, weight=1)
        root.grid_columnconfigure(1, weight=1)
        style = ttk.Style(root)
        style.configure("General.TButton", padding=(10, 8))

        left = tk.Frame(root, bg=BG, width=400)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 20))
        left.grid_propagate(False)
        left.grid_columnconfigure(0, weight=1)
        left.grid_rowconfigure(5, weight=1)
        tk.Label(
            left,
            text="General",
            bg=BG,
            fg=INK,
            anchor="w",
            font=("Segoe UI", 29, "bold"),
        ).grid(row=0, column=0, sticky="ew")

        status = tk.Frame(left, bg=PANEL, padx=14, pady=12)
        status.grid(row=1, column=0, sticky="ew", pady=(11, 16))
        tk.Label(
            status,
            textvariable=self.title,
            bg=PANEL,
            fg=BLUE,
            anchor="w",
            font=("Microsoft YaHei UI", 14, "bold"),
            wraplength=355,
            justify="left",
        ).pack(fill="x")
        tk.Label(
            status,
            textvariable=self.detail,
            bg=PANEL,
            fg=MUTED,
            anchor="w",
            wraplength=355,
            justify="left",
        ).pack(fill="x", pady=(5, 0))

        tk.Label(
            left,
            text="出战卡组",
            bg=BG,
            fg=INK,
            anchor="w",
            font=("Microsoft YaHei UI", 12, "bold"),
        ).grid(row=2, column=0, sticky="ew")
        deck = tk.Frame(left, bg=PANEL, padx=12, pady=7)
        deck.grid(row=3, column=0, sticky="ew", pady=(6, 12))
        deck.grid_columnconfigure((0, 1), weight=1, uniform="cards")
        self.card_labels = []
        for index in range(8):
            label = tk.Label(
                deck,
                text=f"{index + 1:02d}   —",
                bg=PANEL,
                fg=INK,
                anchor="w",
                pady=2,
                font=("Microsoft YaHei UI", 9),
            )
            label.grid(row=index // 2, column=index % 2, sticky="ew")
            self.card_labels.append(label)

        deck_controls = tk.Frame(left, bg=BG)
        deck_controls.grid(row=4, column=0, sticky="ew")
        self.read_deck_button = ttk.Button(
            deck_controls,
            text="读取游戏卡组",
            command=self.read_deck,
            style="General.TButton",
        )
        self.read_deck_button.pack(side="left", padx=(0, 8))
        self.import_button = ttk.Button(
            deck_controls,
            text="从剪贴板导入",
            command=self.import_deck,
            style="General.TButton",
        )
        self.import_button.pack(side="left")
        tk.Label(
            left,
            textvariable=self.notice,
            bg=BG,
            fg=MUTED,
            anchor="nw",
            wraplength=395,
            justify="left",
        ).grid(row=5, column=0, sticky="nsew", pady=10)
        buttons = tk.Frame(left, bg=BG)
        buttons.grid(row=6, column=0, sticky="ew")
        self.stop_button = ttk.Button(
            buttons,
            text="停止 General",
            command=self.stop,
            style="General.TButton",
        )
        self.start_button = ttk.Button(
            buttons,
            text="重新准备",
            command=self.start,
            style="General.TButton",
        )
        self.stop_button.pack(side="left", padx=(0, 7))
        self.start_button.pack(side="left", padx=(0, 7))
        ttk.Button(
            buttons, text="退出", command=self.close, style="General.TButton"
        ).pack(side="right")

        self.canvas = tk.Canvas(root, bg=DARK, highlightthickness=0, width=260)
        self.canvas.grid(row=0, column=1, sticky="nsew")

    def emit(self, event: str, value: Any) -> None:  # noqa: ANN401
        self.events.put((event, value))

    def display(self, frame: np.ndarray | None) -> None:
        self.frame = frame

    def set_phase(self, phase: str) -> None:
        self.phase = phase
        self.title.set(STATUS[phase][0])
        self.detail.set(STATUS[phase][1])
        self.update_buttons()

    def update_buttons(self) -> None:
        busy = self.closing or self.stopping or self.applying
        self.stop_button.configure(
            state="normal"
            if self.phase in ACTIVE_PHASES and not busy
            else "disabled"
        )
        self.start_button.configure(
            state="normal"
            if (
                self.phase in IDLE_PHASES
                and not busy
                and (self.cards or self.runtime is None)
            )
            else "disabled"
        )
        self.import_button.configure(
            state="normal"
            if (
                self.catalog is not None
                and not busy
                and self.runtime is not None
                and self.phase in IDLE_PHASES | {"ready"}
            )
            else "disabled"
        )
        self.read_deck_button.configure(
            state="normal"
            if (
                self.catalog is not None
                and not busy
                and self.runtime is not None
                and self.phase in IDLE_PHASES | DECK_READABLE_PHASES
            )
            else "disabled"
        )

    def start(self) -> None:
        self.stopping = False
        self.notice.set("")
        if self.runtime is None:
            self.catalog = None
            self.runtime = Runtime(self.emit, self.display)
            self.runtime.thread.start()
        else:
            self.runtime.halt_game.clear()
            self.runtime.commands.put(("start", None))
        self.set_phase("loading" if self.catalog is None else "connecting")

    def stop(self) -> None:
        assert self.runtime is not None
        self.stopping = True
        self.runtime.halt_game.set()
        self.title.set("正在停止 General")
        self.detail.set("正在结束当前画面读取与出牌流程。")
        self.update_buttons()

    def close(self) -> None:
        self.closing = True
        self.set_phase("closing")
        if self.runtime is not None:
            self.runtime.shutdown.set()
            self.runtime.halt_game.set()

    def read_deck(self) -> None:
        assert self.runtime is not None
        self.applying = True
        self.notice.set(
            "正在读取 MuMu 的卡组页。请让游戏停在显示八张牌的页面。"
        )
        self.update_buttons()
        self.runtime.commands.put(("read_deck", None))

    def preview_game_deck(self, cards: Sequence[Card]) -> None:
        summary = "\n".join(
            f"{i + 1}. {card_name(card)}   ·   {card.cost} 费"
            for i, card in enumerate(cards)
        )
        confirmed = messagebox.askokcancel(
            "确认游戏里的八张牌",
            f"{summary}\n\n请核对顺序。确定后，General 会按普通形态使用这套牌。",
            parent=self.root,
        )
        if self.closing or self.runtime is None:
            return
        if confirmed:
            self.queue_deck_apply(
                "apply_seen", tuple(card.id_ for card in cards)
            )
        else:
            self.runtime.commands.put(("cancel_deck_read", None))
            self.applying = False
            self.notice.set("已取消，继续使用原卡组。")
            self.update_buttons()

    def import_deck(self) -> None:
        try:
            clipboard = self.root.clipboard_get()
        except tk.TclError:
            messagebox.showwarning(
                "无法导入卡组",
                "剪贴板里没有文字。请先从游戏复制卡组链接。",
                parent=self.root,
            )
            return
        try:
            ids = parse_link(clipboard)
            config, bridge = base_settings()
            assert self.catalog is not None
            cards, _, _ = validated_settings(ids, config, bridge, self.catalog)
        except (DeckError, OSError) as error:
            messagebox.showwarning(
                "无法导入卡组", str(error), parent=self.root
            )
            return
        summary = "\n".join(
            f"{i + 1}. {card_name(card)}   ·   {card.cost} 费"
            for i, card in enumerate(cards)
        )
        if not messagebox.askokcancel(
            "确认导入这套卡组",
            f"{summary}\n\n确定后，两套引擎将按此顺序使用八张牌。",
            parent=self.root,
        ):
            return
        if (
            self.closing
            or self.runtime is None
            or self.phase not in IDLE_PHASES | {"ready"}
        ):
            messagebox.showwarning(
                "无法导入卡组",
                "当前状态不能更换卡组。请先停止 General。",
                parent=self.root,
            )
            return
        self.queue_deck_apply("apply", ids)

    def queue_deck_apply(self, command: str, ids: Iterable[int]) -> None:
        assert self.runtime is not None
        self.applying = True
        if self.phase == "ready":
            self.title.set("正在应用卡组")
        self.notice.set("正在验证 FirstLight 的卡组顺序。")
        self.update_buttons()
        self.runtime.commands.put((command, ids))

    def draw(self) -> None:
        size = self.canvas.winfo_width(), self.canvas.winfo_height()
        frame = self.frame
        if frame is self.drawn_frame and size == self.drawn_size:
            return
        self.drawn_frame, self.drawn_size = frame, size
        self.canvas.delete("all")
        x, y = size[0] // 2, size[1] // 2
        if frame is None:
            self.photo = None
            self.canvas.create_text(x, y, text="等待游戏画面", fill="#c4d2e5")
            return
        height, width = frame.shape[:2]
        scale = min(size[0] / width, size[1] / height)
        width, height = max(1, int(width * scale)), max(1, int(height * scale))
        scaled = cv2.resize(
            frame, (width, height), interpolation=cv2.INTER_AREA
        )
        ppm = f"P6\n{width} {height}\n255\n".encode("ascii") + scaled.tobytes()
        self.photo = tk.PhotoImage(data=ppm, format="PPM")
        self.canvas.create_image(x, y, image=self.photo)

    def tick(self) -> None:
        while True:
            try:
                event, value = self.events.get_nowait()
            except Empty:
                break
            if event == "closed":
                self.runtime = None
                self.applying = self.stopping = False
                self.update_buttons()
            elif self.closing:
                if event == "error":
                    messagebox.showerror(
                        "退出时遇到错误", value, parent=self.root
                    )
            elif event == "phase":
                if value not in ACTIVE_PHASES:
                    self.stopping = False
                if not self.stopping:
                    self.set_phase(value)
            elif event == "catalog":
                self.catalog = value
                self.update_buttons()
            elif event == "deck":
                self.cards = value
                self.applying = False
                for i, (card, label) in enumerate(
                    zip(value, self.card_labels, strict=True), 1
                ):
                    label.configure(
                        text=f"{i:02d}   {card_name(card)}  ·  {card.cost} 费"
                    )
                self.update_buttons()
            elif event == "deck_preview":
                self.preview_game_deck(value)
            elif event == "error":
                self.notice.set(f"{value}\n日志：{LOG_PATH}")
                self.stopping = self.applying = False
                self.set_phase("error")
            elif event == "import_rejected":
                self.applying = False
                self.notice.set(value)
                self.set_phase(self.phase)
            elif event == "notice":
                self.notice.set(value)
        if self.closing and self.runtime is None:
            self.root.destroy()
            return
        self.draw()
        self.root.after(100, self.tick)


def main() -> None:
    logger.remove()
    logger.add(LOG_PATH, encoding="utf-8", rotation="4 MB", retention=2)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    root = tk.Tk()
    root.report_callback_exception = lambda *info: logger.opt(
        exception=info
    ).error("General desktop UI")
    lock = (STATE_DIR / "instance.lock").open("a+b")
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        root.withdraw()
        messagebox.showinfo(
            "General 已打开",
            "这台电脑已经打开了 General 桌面启动器。",
            parent=root,
        )
        root.destroy()
        lock.close()
        return
    try:
        window = GeneralWindow(root)
        window.start()
        root.mainloop()
    finally:
        lock.close()


if __name__ == "__main__":
    with patch.object(subprocess, "Popen", HiddenPopen):
        if sys.argv[1:] == ["--check"]:
            check_offline()
        else:
            main()
