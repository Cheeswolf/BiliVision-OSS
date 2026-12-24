"""Windows control panel. Only manage the process started by this window."""
from pathlib import Path
import http.client
import json
import os
import socket
import subprocess
import sys
import tkinter as tk
from tkinter import ttk, messagebox

from launch_config import configure

ROOT = Path(__file__).resolve().parents[1]


def healthy():
    conn = http.client.HTTPConnection("127.0.0.1", 8765, timeout=0.4)
    try:
        conn.request("GET", "/healthz")
        response = conn.getresponse()
        return response.status == 200 and json.loads(response.read(512)).get("status") == "ok"
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        conn.close()


class Panel:
    def __init__(self, window):
        self.window = window
        self.process = None
        window.title("BiliVision")
        frame = ttk.Frame(window, padding=24)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="BiliVision", font=("Segoe UI", 20, "bold")).pack(anchor="w")
        self.status = ttk.Label(frame, text="准备启动")
        self.status.pack(anchor="w", pady=10)
        ttk.Label(frame, text="已有 HTTPS 域名（本机使用请留空）").pack(anchor="w")
        self.domain = ttk.Entry(frame, width=54)
        self.domain.pack(fill="x", pady=6)
        self.address = tk.StringVar()
        ttk.Entry(frame, textvariable=self.address, state="readonly").pack(fill="x")
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=14)
        self.run = ttk.Button(row, text="启动", command=self.start)
        self.run.pack(side="left")
        self.halt = ttk.Button(row, text="停止", command=self.stop, state="disabled")
        self.halt.pack(side="left", padx=6)
        ttk.Button(row, text="打开密码目录", command=self.folder).pack(side="right")
        ttk.Label(frame, text="关闭窗口会停止本次启动的服务。远程使用需另配 HTTPS 入口。").pack()
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.after(100, self.start)

    def folder(self):
        folder = ROOT / "secrets"
        if folder.is_dir():
            os.startfile(str(folder))

    def start(self):
        if self.process is not None:
            return
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 8765))
            env = configure(ROOT / "secrets", self.domain.get())
            self.process = subprocess.Popen(
                [sys.executable, "-m", "bili_vision.server"], env=env, cwd=ROOT)
        except (OSError, ValueError) as exc:
            self.status.configure(text="启动失败，请检查端口、域名和文件权限")
            messagebox.showerror("BiliVision", str(exc))
            return
        self.address.set(env["BILIVISION_PUBLIC_URL"] + "/mcp")
        self.domain.configure(state="disabled")
        self.run.configure(state="disabled")
        self.halt.configure(state="normal")
        self.poll(self.process)

    def poll(self, proc):
        if self.process is not proc:
            return
        if proc.poll() is not None:
            self.stop()
            self.status.configure(text="服务已退出，请查看控制台")
            return
        self.status.configure(text="本机服务在线" if healthy() else "等待本机服务响应…")
        self.window.after(2000, self.poll, proc)

    def stop(self):
        proc = self.process
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        self.process = None
        self.address.set("")
        self.domain.configure(state="normal")
        self.run.configure(state="normal")
        self.halt.configure(state="disabled")
        self.status.configure(text="已停止")

    def close(self):
        self.stop()
        self.window.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    Panel(root)
    root.mainloop()
