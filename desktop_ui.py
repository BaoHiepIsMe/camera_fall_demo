"""UI máy tính: bấm Run để chạy server phát hiện ngã (BE). Có ngã thì UI báo.

    python desktop_ui.py

App điện thoại vẫn kết nối vào cùng server (địa chỉ hiện ngay trên UI).
"""
import io
import json
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.request
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

from PIL import Image, ImageTk

ROOT = Path(__file__).resolve().parent
SERVER_DIR = ROOT / "server"
PORT = 8000
BASE = f"http://127.0.0.1:{PORT}"
PREVIEW_W = 640


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def http_get(path, timeout=2.0):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return r.read()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Phát hiện té ngã")
        self.geometry("720x760")
        self.proc = None
        self.log_f = None
        self.q = queue.Queue()
        self.stop_poll = threading.Event()
        self.last_event = 0
        self.photo = None
        self.cam_id = None
        self.flash_on = False
        self.alert_active = False

        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Nguồn test (tuỳ chọn, để trống):").pack(side="left")
        self.source = tk.StringVar(value="")
        ttk.Entry(top, textvariable=self.source, width=34).pack(side="left", padx=6)
        self.btn = ttk.Button(top, text="Run", command=self.toggle)
        self.btn.pack(side="left")

        self.banner = tk.Label(self, text="Chưa chạy", font=("Segoe UI", 20, "bold"),
                               bg="#888888", fg="white", pady=14)
        self.banner.pack(fill="x", padx=8, pady=4)
        self.banner.bind("<Button-1>", lambda e: self.ack())

        self.info = ttk.Label(self, text=f"App điện thoại kết nối: http://{lan_ip()}:{PORT}")
        self.info.pack(anchor="w", padx=10)
        self.stat = ttk.Label(self, text="")
        self.stat.pack(anchor="w", padx=10)

        self.video = tk.Label(self, bg="black")
        self.video.pack(padx=8, pady=6)

        ttk.Label(self, text="Lịch sử cảnh báo (bấm banner đỏ để tắt báo):").pack(anchor="w", padx=10)
        self.listbox = tk.Listbox(self, height=6)
        self.listbox.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self.tick)
        self.after(500, self.flash)

    # ---- run / stop ----------------------------------------------------
    def toggle(self):
        if self.proc is None:
            self.start()
        else:
            self.stop()

    def start(self):
        src = self.source.get().strip()
        self.log_f = open(SERVER_DIR / "server.log", "w", encoding="utf-8")
        cmd = [sys.executable, "-u", "server.py", "--port", str(PORT)]
        if src:  # chỉ để test nhanh; bình thường camera được thêm từ app điện thoại
            cmd += ["--source", src]
        self.proc = subprocess.Popen(cmd, cwd=SERVER_DIR, stdout=self.log_f, stderr=subprocess.STDOUT,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.last_event = 0
        self.stop_poll.clear()
        threading.Thread(target=self.poll_loop, daemon=True).start()
        self.btn.config(text="Stop")
        self.set_banner("Đang khởi động (tải model)...", "#b8860b")

    def stop(self):
        self.stop_poll.set()
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None
        if self.log_f:
            self.log_f.close()
            self.log_f = None
        self.alert_active = False
        self.btn.config(text="Run")
        self.set_banner("Chưa chạy", "#888888")
        self.stat.config(text="")
        self.video.config(image="")
        self.photo = None

    def on_close(self):
        self.stop()
        self.destroy()

    # ---- banner --------------------------------------------------------
    def set_banner(self, text, color):
        self.banner.config(text=text, bg=color)

    def ack(self):
        if self.alert_active:
            self.alert_active = False
            self.set_banner("Bình thường", "#2e8b57")

    def flash(self):
        if self.alert_active:
            self.flash_on = not self.flash_on
            self.banner.config(bg="#d00000" if self.flash_on else "#7a0000")
        self.after(500, self.flash)

    # ---- polling thread ------------------------------------------------
    def poll_loop(self):
        last_img = 0.0
        last_info = 0.0
        while not self.stop_poll.is_set():
            try:
                now = time.time()
                if now - last_info > 1.0:
                    last_info = now
                    cams = json.loads(http_get("/cameras"))["cameras"]
                    ev = json.loads(http_get(f"/events?after={self.last_event}"))["events"]
                    self.q.put(("info", cams, ev))
                if now - last_img > 0.15:
                    last_img = now
                    if self.cam_id:
                        data = http_get(f"/cameras/{self.cam_id}/snapshot.jpg")
                        self.q.put(("img", data))
            except Exception:  # noqa: BLE001  server chưa sẵn sàng / đang tải model
                self.q.put(("down",))
                time.sleep(0.5)
            time.sleep(0.05)

    def tick(self):
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "img":
                    self.show_img(msg[1])
                elif msg[0] == "info":
                    self.on_info(msg[1], msg[2])
                elif msg[0] == "down" and self.proc is not None and not self.alert_active:
                    if self.proc.poll() is not None:
                        self.set_banner("Server đã dừng - xem server/server.log", "#555555")
                    else:
                        self.set_banner("Đang khởi động (tải model)...", "#b8860b")
        except queue.Empty:
            pass
        self.after(50, self.tick)

    def show_img(self, data):
        img = Image.open(io.BytesIO(data))
        h = int(img.height * PREVIEW_W / img.width)
        self.photo = ImageTk.PhotoImage(img.resize((PREVIEW_W, h)))
        self.video.config(image=self.photo)

    def on_info(self, cams, events):
        self.cam_id = cams[0]["id"] if cams else None
        if cams:
            self.stat.config(text="\n".join(
                f"{c['name']}: {'OK' if c['sourceOk'] else 'KHÔNG ĐỌC ĐƯỢC HÌNH'} | "
                f"{c['fps']} FPS | {c['people']} người | {c['state']}" for c in cams))
        else:
            self.stat.config(text="Chưa có camera. Mở app, quét và kết nối camera.")
            self.video.config(image="")
            self.photo = None
        for e in events:
            self.last_event = max(self.last_event, int(e["id"]))
            t = datetime.fromisoformat(e["time"]).astimezone().strftime("%H:%M:%S")
            self.listbox.insert(0, f"{t}  NGÃ - người #{e['trackId']} ({e['cameraName']})")
            self.alert_active = True
            self.set_banner(f"PHÁT HIỆN NGÃ lúc {t}!", "#d00000")
            try:
                import winsound
                winsound.Beep(1200, 400)
            except Exception:  # noqa: BLE001
                self.bell()
            self.deiconify()
            self.lift()
            self.attributes("-topmost", True)
            self.after(1500, lambda: self.attributes("-topmost", False))
        if not self.alert_active:
            if cams and any(c["sourceOk"] for c in cams):
                self.set_banner("Bình thường", "#2e8b57")
            else:
                self.set_banner("Server đang chạy - chờ app thêm camera", "#1f5fa8")


if __name__ == "__main__":
    App().mainloop()
