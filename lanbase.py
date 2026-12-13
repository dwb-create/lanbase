# -*- coding: utf-8 -*-
"""LanBase — файлы, чат и контроль для двух компов в домашней сети."""

import json
import os
import queue
import socket
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

APP_NAME = "LanBase"
APP_VERSION = "1.3"
DISCOVER_PORT = 51820
SYNC_PORT = 51821
CHAT_PORT = 51822
NOTEPAD_PORT = 51823
MAGIC = "LANSCAN-v1"
CHUNK = 64 * 1024
PRESENCE_INTERVAL = 5
PEER_TIMEOUT = 12
GAME_PORTS = {
    25565: "Minecraft",
    27015: "Source (CS и др.)",
    7777: "Terraria",
    2457: "Valheim",
    28015: "Rust",
}
if getattr(sys, "frozen", False):
    HERE = os.path.dirname(sys.executable)
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "settings.json")
AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_NAME = "LanBase"


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def save_settings(settings):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(settings, f, ensure_ascii=False)
    except OSError:
        pass


def scan_games(ip, ports=None, timeout=0.3):
    if ports is None:
        ports = GAME_PORTS
    found = []
    for port, label in ports.items():
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                found.append(f"{label}:{port}")
        except OSError:
            pass
    return found


def get_autostart():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as key:
            winreg.QueryValueEx(key, AUTOSTART_NAME)
            return True
    except OSError:
        return False


def set_autostart(enabled):
    import winreg
    if getattr(sys, "frozen", False):
        command = f'"{sys.executable}"'
    else:
        exe = sys.executable
        pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(pythonw):
            exe = pythonw
        script = os.path.join(HERE, "lanbase.py")
        command = f'"{exe}" "{script}"'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY, 0,
                        winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, AUTOSTART_NAME)
            except FileNotFoundError:
                pass


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# ---------- Discovery ----------

def discovery_listener(stop_event, peers, name_holder):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", DISCOVER_PORT))
    except OSError:
        sock.close()
        return
    sock.settimeout(0.5)
    while not stop_event.is_set():
        try:
            data, addr = sock.recvfrom(2048)
        except socket.timeout:
            continue
        except OSError:
            break
        try:
            msg = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if msg.get("magic") != MAGIC:
            continue
        ip = msg.get("ip", addr[0])
        peers[ip] = {
            "name": msg.get("name", "?"),
            "version": msg.get("version", "?"),
            "last_seen": time.time(),
        }
        if msg.get("presence"):
            continue
        reply = {
            "magic": MAGIC,
            "name": name_holder.get("name", socket.gethostname()),
            "ip": local_ip(),
            "version": APP_VERSION,
        }
        try:
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)
        except OSError:
            pass
    sock.close()


def presence_broadcaster(stop_event, name_holder):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    while not stop_event.is_set():
        msg = json.dumps({
            "magic": MAGIC,
            "name": name_holder.get("name", socket.gethostname()),
            "ip": local_ip(),
            "version": APP_VERSION,
            "presence": True,
        }).encode("utf-8")
        try:
            sock.sendto(msg, ("255.255.255.255", DISCOVER_PORT))
        except OSError:
            break
        stop_event.wait(PRESENCE_INTERVAL)
    sock.close()


def scan_network(found_queue):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.5)
    devices = {}
    try:
        sock.sendto(json.dumps({"magic": MAGIC}).encode("utf-8"),
                    ("255.255.255.255", DISCOVER_PORT))
        deadline = time.time() + 2.0
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            try:
                msg = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if msg.get("magic") != MAGIC:
                continue
            ip = msg.get("ip", addr[0])
            devices[ip] = msg
    finally:
        sock.close()
    for dev in devices.values():
        found_queue.put(dev)


# ---------- Sync agent (receiving side) ----------

def recv_exact(conn, n):
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


def recv_line(conn):
    buf = b""
    while not buf.endswith(b"\n"):
        chunk = conn.recv(1)
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf[:-1].decode("utf-8")


def sync_agent(base_dir, stop_event, log_queue, inbox_queue=None):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", SYNC_PORT))
    except OSError:
        log_queue.put("Порт синхронизации занят — приём отключён")
        sock.close()
        return
    sock.listen(5)
    sock.settimeout(0.5)
    while not stop_event.is_set():
        try:
            conn, addr = sock.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(target=handle_sync_request,
                         args=(conn, addr, base_dir, log_queue, inbox_queue),
                         daemon=True).start()
    sock.close()


def handle_sync_request(conn, addr, base_dir, log_queue, inbox_queue=None):
    try:
        cmd = recv_line(conn)
        if cmd == "LIST":
            manifest = scan_manifest(base_dir)
            payload = json.dumps(manifest).encode("utf-8")
            conn.sendall(f"{len(payload)}\n".encode("utf-8") + payload)
            log_queue.put(f"{addr[0]}: отправлена карта папки ({len(manifest)} файлов)")
        elif cmd.startswith("PUSH"):
            count = int(cmd.split()[1])
            received = 0
            for _ in range(count):
                hlen = int(recv_line(conn))
                header = json.loads(recv_exact(conn, hlen).decode("utf-8"))
                remaining = header["size"]
                dest = os.path.join(base_dir, header["relpath"])
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as f:
                    while remaining > 0:
                        chunk = conn.recv(min(CHUNK, remaining))
                        if not chunk:
                            raise ConnectionError("обрыв при передаче")
                        f.write(chunk)
                        remaining -= len(chunk)
                mtime_ns = header.get("mtime_ns")
                if mtime_ns:
                    os.utime(dest, ns=(time.time_ns(), mtime_ns))
                received += 1
                log_queue.put(f"принят {header['relpath']} от {addr[0]}")
                if inbox_queue is not None:
                    inbox_queue.put((time.strftime("%H:%M"),
                                     header["relpath"], addr[0], dest))
            conn.sendall(b"OK\n")
            log_queue.put(f"готово: получено {received} файлов")
        elif cmd == "PUTFILE":
            hlen = int(recv_line(conn))
            header = json.loads(recv_exact(conn, hlen).decode("utf-8"))
            name = os.path.basename(header["filename"])
            if not name:
                raise ValueError("пустое имя файла")
            remaining = header["size"]
            dest = os.path.join(base_dir, name)
            with open(dest, "wb") as f:
                while remaining > 0:
                    chunk = conn.recv(min(CHUNK, remaining))
                    if not chunk:
                        raise ConnectionError("обрыв при передаче")
                    f.write(chunk)
                    remaining -= len(chunk)
            mtime_ns = header.get("mtime_ns")
            if mtime_ns:
                os.utime(dest, ns=(time.time_ns(), mtime_ns))
            conn.sendall(b"OK\n")
            log_queue.put(f"принят файл {name} от {addr[0]}")
            if inbox_queue is not None:
                inbox_queue.put((time.strftime("%H:%M"), name, addr[0], dest))
        else:
            log_queue.put(f"{addr[0]}: неизвестная команда {cmd!r}")
    except (ConnectionError, OSError, json.JSONDecodeError, ValueError) as e:
        log_queue.put(f"{addr[0]}: ошибка приёма — {e}")
    finally:
        try:
            conn.close()
        except OSError:
            pass


def scan_manifest(base_dir):
    manifest = {}
    for root, _dirs, files in os.walk(base_dir):
        for name in files:
            full = os.path.join(root, name)
            rel = os.path.relpath(full, base_dir)
            try:
                st = os.stat(full)
            except OSError:
                continue
            manifest[rel] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
    return manifest


# ---------- Sync initiator (sending side) ----------

def push_folder(host, port, src_dir, dest_dir, log_queue, progress):
    remote_manifest = request_manifest(host, port)
    local_manifest = scan_manifest(src_dir)
    to_push = []
    for rel, info in local_manifest.items():
        r = remote_manifest.get(rel)
        if r is None or r["size"] != info["size"] or r["mtime_ns"] != info["mtime_ns"]:
            to_push.append(rel)
    total = len(to_push)
    log_queue.put(f"Нужно передать: {total} файлов")
    if total == 0:
        log_queue.put("Всё уже синхронизировано")
        progress(1.0)
        return
    conn = socket.create_connection((host, port), timeout=10)
    try:
        conn.sendall(f"PUSH {total}\n".encode("utf-8"))
        for i, rel in enumerate(to_push, 1):
            full = os.path.join(src_dir, rel)
            st = os.stat(full)
            header = json.dumps({
                "relpath": rel,
                "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
            }).encode("utf-8")
            conn.sendall(f"{len(header)}\n".encode("utf-8") + header)
            with open(full, "rb") as f:
                while True:
                    chunk = f.read(CHUNK)
                    if not chunk:
                        break
                    conn.sendall(chunk)
            log_queue.put(f"отправлен {rel}")
            progress(i / total)
        ack = recv_line(conn)
        if ack != "OK":
            raise ConnectionError(f"приёмник ответил: {ack!r}")
        log_queue.put(f"синхронизация завершена: {total} файлов в {dest_dir}")
    finally:
        conn.close()


def request_manifest(host, port):
    conn = socket.create_connection((host, port), timeout=10)
    try:
        conn.sendall(b"LIST\n")
        hlen = int(recv_line(conn))
        payload = recv_exact(conn, hlen)
        return json.loads(payload.decode("utf-8"))
    finally:
        conn.close()


def send_file_to(host, port, path, log_queue):
    name = os.path.basename(path)
    st = os.stat(path)
    header = json.dumps({
        "filename": name,
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
    }).encode("utf-8")
    conn = socket.create_connection((host, port), timeout=10)
    try:
        conn.sendall(b"PUTFILE\n")
        conn.sendall(f"{len(header)}\n".encode("utf-8") + header)
        with open(path, "rb") as f:
            while True:
                chunk = f.read(CHUNK)
                if not chunk:
                    break
                conn.sendall(chunk)
        ack = recv_line(conn)
        if ack != "OK":
            raise ConnectionError(f"приёмник ответил: {ack!r}")
        log_queue.put(f"файл {name} отправлен на {host}")
    finally:
        conn.close()


# ---------- Chat ----------

def chat_listener(stop_event, chat_queue):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", CHAT_PORT))
    except OSError:
        chat_queue.put(("!", "", "Порт чата занят — приём сообщений отключён"))
        sock.close()
        return
    sock.listen(5)
    sock.settimeout(0.5)
    while not stop_event.is_set():
        try:
            conn, addr = sock.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(target=handle_chat_conn,
                         args=(conn, addr, chat_queue), daemon=True).start()
    sock.close()


def handle_chat_conn(conn, addr, chat_queue):
    try:
        conn.settimeout(5)
        line = recv_line(conn)
        msg = json.loads(line)
        text = str(msg.get("text", ""))[:2000]
        name = str(msg.get("name", "?"))[:64]
        chat_queue.put((addr[0], name, text))
    except (ConnectionError, OSError, json.JSONDecodeError, UnicodeDecodeError):
        pass
    finally:
        try:
            conn.close()
        except OSError:
            pass


def send_chat(host, name, text):
    payload = json.dumps({"name": name, "text": text}).encode("utf-8")
    with socket.create_connection((host, CHAT_PORT), timeout=5) as conn:
        conn.sendall(payload + b"\n")


# ---------- Shared notepad ----------

def notepad_listener(stop_event, notes_queue):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", NOTEPAD_PORT))
    except OSError:
        notes_queue.put(("!", "", "Порт блокнота занят — приём отключён", -1))
        sock.close()
        return
    sock.listen(5)
    sock.settimeout(0.5)
    while not stop_event.is_set():
        try:
            conn, addr = sock.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(target=handle_notepad_conn,
                         args=(conn, addr, notes_queue), daemon=True).start()
    sock.close()


def handle_notepad_conn(conn, addr, notes_queue):
    try:
        conn.settimeout(5)
        msg = json.loads(recv_line(conn))
        text = str(msg.get("text", ""))[:100000]
        name = str(msg.get("name", "?"))[:64]
        version = int(msg.get("version", 0))
        notes_queue.put((addr[0], name, text, version))
    except (ConnectionError, OSError, json.JSONDecodeError, UnicodeDecodeError,
            ValueError, TypeError):
        pass
    finally:
        try:
            conn.close()
        except OSError:
            pass


def send_notepad(host, name, text, version):
    payload = json.dumps({
        "name": name,
        "text": text,
        "version": version,
    }).encode("utf-8")
    with socket.create_connection((host, NOTEPAD_PORT), timeout=5) as conn:
        conn.sendall(payload + b"\n")


# ---------- GUI ----------

class App:
    def __init__(self, root):
        self.root = root
        root.title(f"{APP_NAME} v{APP_VERSION}")
        root.geometry("780x640")
        self.devices = {}
        self.peers = {}
        self.log_queue = queue.Queue()
        self.chat_queue = queue.Queue()
        self.inbox_queue = queue.Queue()
        self.notes_queue = queue.Queue()
        self.tray_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.sync_dir = os.path.join(os.path.expanduser("~"), "LAN-Sync")
        os.makedirs(self.sync_dir, exist_ok=True)
        settings = load_settings()
        self.name_holder = {"name": str(settings.get("name")
                                       or socket.gethostname())[:64]}
        self.dnd = False
        self.tray = None
        self.note_file = os.path.join(HERE, "notes.txt")
        self.note_version = 0
        self._note_applying = False
        self._note_scheduled = None
        self._inbox_counter = 0
        self.inbox_paths = {}
        self._status_tick = 0

        threading.Thread(target=discovery_listener,
                         args=(self.stop_event, self.peers, self.name_holder),
                         daemon=True).start()
        threading.Thread(target=presence_broadcaster,
                         args=(self.stop_event, self.name_holder),
                         daemon=True).start()
        threading.Thread(target=sync_agent,
                         args=(self.sync_dir, self.stop_event,
                               self.log_queue, self.inbox_queue),
                         daemon=True).start()
        threading.Thread(target=chat_listener,
                         args=(self.stop_event, self.chat_queue),
                         daemon=True).start()
        threading.Thread(target=notepad_listener,
                         args=(self.stop_event, self.notes_queue),
                         daemon=True).start()

        self._build_ui()
        self._setup_tray()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll()

    def _build_ui(self):
        notebook = ttk.Notebook(self.root)
        notebook.pack(fill="both", expand=True, padx=8, pady=(8, 0))

        tab1 = ttk.Frame(notebook, padding=4)
        notebook.add(tab1, text="Устройства и синхронизация")
        tab2 = ttk.Frame(notebook, padding=4)
        notebook.add(tab2, text="Чат")
        tab3 = ttk.Frame(notebook, padding=4)
        notebook.add(tab3, text="Входящие")
        tab4 = ttk.Frame(notebook, padding=4)
        notebook.add(tab4, text="Общий блокнот")

        top = ttk.Frame(tab1)
        top.pack(fill="x")
        ttk.Label(top, text="Устройства в сети:").pack(side="left")
        top_right = ttk.Frame(top)
        top_right.pack(side="right")
        self.scan_btn = ttk.Button(top_right, text="Сканировать",
                                   command=self._scan)
        self.scan_btn.pack(side="left")
        self.games_btn = ttk.Button(top_right, text="Игры",
                                    command=self._check_games)
        self.games_btn.pack(side="left", padx=(6, 0))
        self.dnd_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(top_right, text="Не беспокоить", variable=self.dnd_var,
                        command=self._toggle_dnd).pack(side="left", padx=(6, 0))

        namerow = ttk.Frame(tab1)
        namerow.pack(fill="x", pady=(4, 0))
        ttk.Label(namerow, text="Твоё имя:").pack(side="left")
        self.name_var = tk.StringVar(value=self.name_holder["name"])
        ttk.Entry(namerow, textvariable=self.name_var,
                  width=24).pack(side="left", padx=4)
        ttk.Button(namerow, text="Сохранить", command=self._save_name
                   ).pack(side="left")
        self.autostart_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(namerow, text="Запускать с Windows",
                        variable=self.autostart_var,
                        command=self._toggle_autostart
                        ).pack(side="left", padx=(10, 0))
        try:
            self.autostart_var.set(get_autostart())
        except OSError:
            pass

        mid = ttk.Frame(tab1)
        mid.pack(fill="both", expand=False, pady=(4, 0))
        cols = ("name", "ip", "status", "version", "games")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", height=6)
        self.tree.heading("name", text="Имя компьютера")
        self.tree.heading("ip", text="IP-адрес")
        self.tree.heading("status", text="Статус")
        self.tree.heading("version", text="Версия")
        self.tree.heading("games", text="Игровые серверы")
        self.tree.column("name", width=170)
        self.tree.column("ip", width=120)
        self.tree.column("status", width=80)
        self.tree.column("version", width=60)
        self.tree.column("games", width=200)
        self.tree.pack(fill="both", expand=True)

        sync = ttk.LabelFrame(tab1, text="Синхронизация папки (отправка)",
                              padding=8)
        sync.pack(fill="x", pady=8)
        row1 = ttk.Frame(sync)
        row1.pack(fill="x")
        ttk.Label(row1, text="Папка:").pack(side="left")
        self.src_var = tk.StringVar()
        ttk.Entry(row1, textvariable=self.src_var).pack(side="left", fill="x",
                                                        expand=True, padx=4)
        ttk.Button(row1, text="Обзор...", command=self._pick_src).pack(side="left")
        row2 = ttk.Frame(sync)
        row2.pack(fill="x", pady=(4, 0))
        ttk.Label(row2, text="Куда:").pack(side="left")
        self.dest_combo = ttk.Combobox(row2, state="readonly")
        self.dest_combo.pack(side="left", fill="x", expand=True, padx=4)
        self.push_btn = ttk.Button(row2, text="Синхронизировать",
                                   command=self._push)
        self.push_btn.pack(side="left")
        self.progress = ttk.Progressbar(sync, maximum=100)
        self.progress.pack(fill="x", pady=(6, 0))

        quick = ttk.LabelFrame(tab1, text="Быстрая передача файла", padding=8)
        quick.pack(fill="x", pady=(0, 8))
        row3 = ttk.Frame(quick)
        row3.pack(fill="x")
        ttk.Label(row3, text="Устройство выбирается в списке выше.").pack(
            side="left")
        self.file_btn = ttk.Button(row3, text="Отправить файл...",
                                   command=self._send_file)
        self.file_btn.pack(side="right")

        bottom = ttk.LabelFrame(tab1, text="Журнал", padding=4)
        bottom.pack(fill="both", expand=True)
        self.log = tk.Text(bottom, height=8, state="disabled")
        self.log.pack(fill="both", expand=True)

        chat_frame = ttk.Frame(tab2)
        chat_frame.pack(fill="both", expand=True)
        self.chat = tk.Text(chat_frame, state="disabled", wrap="word")
        self.chat.pack(fill="both", expand=True)
        chat_input = ttk.Frame(chat_frame)
        chat_input.pack(fill="x", pady=(6, 0))
        self.chat_var = tk.StringVar()
        entry = ttk.Entry(chat_input, textvariable=self.chat_var)
        entry.pack(side="left", fill="x", expand=True)
        entry.bind("<Return>", lambda e: self._send_chat())
        ttk.Button(chat_input, text="Отправить", command=self._send_chat
                   ).pack(side="left", padx=(6, 0))
        ttk.Label(chat_frame,
                  text="Отправка выбранному устройству; если ничего не выбрано — всем найденным."
                  ).pack(fill="x", pady=(4, 0))

        inbox_frame = ttk.Frame(tab3)
        inbox_frame.pack(fill="both", expand=True)
        icols = ("time", "name", "from")
        self.inbox_tree = ttk.Treeview(inbox_frame, columns=icols,
                                       show="headings", height=12)
        self.inbox_tree.heading("time", text="Время")
        self.inbox_tree.heading("name", text="Файл")
        self.inbox_tree.heading("from", text="От кого")
        self.inbox_tree.column("time", width=80)
        self.inbox_tree.column("name", width=340)
        self.inbox_tree.column("from", width=140)
        self.inbox_tree.pack(side="left", fill="both", expand=True)
        inbox_side = ttk.Frame(inbox_frame)
        inbox_side.pack(side="left", fill="y", padx=(6, 0))
        ttk.Button(inbox_side, text="Открыть файл",
                   command=self._open_inbox).pack(fill="x")
        ttk.Label(inbox_frame,
                  text="Двойной клик — открыть.\nФайлы сохраняются в:\n"
                       + self.sync_dir
                  ).pack(side="left", padx=6)

        note_frame = ttk.Frame(tab4)
        note_frame.pack(fill="both", expand=True)
        self.notepad = tk.Text(note_frame, wrap="word", undo=True)
        self.notepad.pack(fill="both", expand=True)
        self.notepad.bind("<<Modified>>", self._note_modified)
        self.note_status = ttk.Label(note_frame, text="Пусто — просто начни печатать")
        self.note_status.pack(fill="x", pady=(4, 0))
        if os.path.exists(self.note_file):
            try:
                with open(self.note_file, encoding="utf-8") as f:
                    self.notepad.insert("1.0", f.read())
                self.notepad.edit_modified(False)
            except OSError:
                pass

        self._log(f"Папка приёмника: {self.sync_dir}")
        self._log("Готов к работе. Устройства видны автоматически, "
                  "кнопка «Сканировать» — для полного списка.")

    def _pick_src(self):
        path = filedialog.askdirectory()
        if path:
            self.src_var.set(path)

    def _scan(self):
        self.scan_btn.config(state="disabled")
        self._log("Сканирую сеть...")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        found = queue.Queue()
        scan_network(found)
        count = 0
        while not found.empty():
            dev = found.get()
            dev["last_seen"] = time.time()
            self.devices[dev["ip"]] = dev
            count += 1
        self.root.after(0, self._render_devices)
        self.root.after(0, lambda: self.scan_btn.config(state="normal"))
        self.root.after(0, lambda: self._log(f"Найдено устройств: {count}"))

    def _all_devices(self):
        merged = {}
        for ip, dev in self.devices.items():
            merged[ip] = dev
        for ip, peer in self.peers.items():
            base = merged.setdefault(ip, {})
            base.setdefault("name", peer.get("name", "?"))
            base.setdefault("version", peer.get("version", "?"))
            base["last_seen"] = peer.get("last_seen", 0)
        return merged

    def _is_online(self, dev):
        return time.time() - dev.get("last_seen", 0) < PEER_TIMEOUT

    def _render_devices(self):
        self.tree.delete(*self.tree.get_children())
        self.dest_combo["values"] = []
        for ip, dev in sorted(self._all_devices().items(),
                              key=lambda x: x[1].get("name", "?")):
            status = "В сети" if self._is_online(dev) else "Оффлайн"
            games = ", ".join(dev.get("games", [])) or "—"
            self.tree.insert("", "end", iid=ip, values=(
                dev.get("name", "?"), ip, status, dev.get("version", "?"),
                games))
            self.dest_combo["values"] = list(self.dest_combo["values"]) + [
                f"{dev.get('name', '?')} ({ip})"]

    def _update_statuses(self):
        all_dev = self._all_devices()
        for iid in self.tree.get_children():
            dev = all_dev.get(iid)
            if dev is None:
                continue
            status = "В сети" if self._is_online(dev) else "Оффлайн"
            vals = list(self.tree.item(iid, "values"))
            if len(vals) >= 3 and vals[2] != status:
                vals[2] = status
                self.tree.item(iid, values=tuple(vals))

    def _save_name(self):
        name = self.name_var.get().strip()[:64]
        if not name:
            messagebox.showwarning(APP_NAME, "Имя не может быть пустым")
            return
        self.name_holder["name"] = name
        save_settings({"name": name})
        self._log(f"Имя сохранено: {name}")

    def _toggle_dnd(self):
        self.dnd = self.dnd_var.get()
        self._log("Режим «Не беспокоить» включён" if self.dnd
                  else "Режим «Не беспокоить» выключен")

    def _toggle_autostart(self):
        try:
            set_autostart(self.autostart_var.get())
            self._log("Автозапуск с Windows включён" if self.autostart_var.get()
                      else "Автозапуск с Windows выключен")
        except OSError as e:
            messagebox.showerror(APP_NAME, f"Не удалось изменить автозапуск: {e}")
            self.autostart_var.set(not self.autostart_var.get())

    def _check_games(self):
        if not self.devices:
            messagebox.showwarning(APP_NAME,
                                   "Сначала найди устройства («Сканировать»)")
            return
        self.games_btn.config(state="disabled")
        threading.Thread(target=self._check_games_worker, daemon=True).start()

    def _check_games_worker(self):
        total = 0
        for ip in list(self.devices):
            games = scan_games(ip)
            self.devices[ip]["games"] = games
            total += len(games)
        self.root.after(0, self._render_devices)
        self.root.after(0, lambda: self.games_btn.config(state="normal"))
        self.root.after(0, lambda: self._log(
            f"Проверка игровых серверов: найдено {total}"))

    def _selected_ip(self):
        return self.tree.focus() or None

    def _push(self):
        ip = self._selected_ip()
        if not ip:
            messagebox.showwarning(APP_NAME, "Выбери устройство в списке")
            return
        src = self.src_var.get().strip()
        if not src or not os.path.isdir(src):
            messagebox.showwarning(APP_NAME, "Укажи существующую папку для отправки")
            return
        dev = self.devices.get(ip)
        if not dev:
            return
        self.push_btn.config(state="disabled")
        self.progress["value"] = 0
        threading.Thread(target=self._push_worker,
                         args=(dev["ip"], src), daemon=True).start()

    def _push_worker(self, host, src):
        try:
            push_folder(host, SYNC_PORT, src, self.sync_dir,
                        self.log_queue,
                        lambda p: self.root.after(
                            0, lambda: self.progress.config(value=p * 100)))
        except (OSError, ConnectionError) as e:
            self.log_queue.put(f"Ошибка синхронизации: {e}")
        finally:
            self.root.after(0, lambda: self.push_btn.config(state="normal"))

    def _send_file(self):
        ip = self._selected_ip()
        if not ip:
            messagebox.showwarning(APP_NAME, "Выбери устройство в списке")
            return
        path = filedialog.askfilename(title="Выбери файл для отправки")
        if not path:
            return
        dev = self.devices.get(ip)
        if not dev:
            return
        self.file_btn.config(state="disabled")
        threading.Thread(target=self._send_file_worker,
                         args=(dev["ip"], path), daemon=True).start()

    def _send_file_worker(self, host, path):
        try:
            send_file_to(host, SYNC_PORT, path, self.log_queue)
        except (OSError, ConnectionError) as e:
            self.log_queue.put(f"Ошибка отправки файла: {e}")
        finally:
            self.root.after(0, lambda: self.file_btn.config(state="normal"))

    def _send_chat(self):
        text = self.chat_var.get().strip()
        if not text:
            return
        targets = []
        ip = self._selected_ip()
        if ip and ip in self.devices:
            targets = [ip]
        else:
            targets = list(self.devices)
        if not targets:
            messagebox.showwarning(APP_NAME,
                                   "Сначала нажми «Сканировать» — устройств нет")
            return
        name = self.name_holder["name"]
        errors = []
        for t in targets:
            try:
                send_chat(t, name, text)
            except OSError as e:
                errors.append(f"{t}: {e}")
        self.chat_var.set("")
        if errors:
            for err in errors:
                self._chat_add("!", "Система", f"Не отправлено — {err}")

    def _open_inbox(self):
        sel = self.inbox_tree.selection()
        if not sel:
            return
        path = self.inbox_paths.get(sel[0])
        if not path or not os.path.exists(path):
            messagebox.showwarning(APP_NAME, "Файл не найден")
            return
        try:
            os.startfile(path)
        except OSError as e:
            messagebox.showerror(APP_NAME, f"Не удалось открыть: {e}")

    def _note_modified(self, _event=None):
        if not self.notepad.edit_modified():
            return
        if self._note_applying:
            self.notepad.edit_modified(False)
            return
        if self._note_scheduled:
            self.root.after_cancel(self._note_scheduled)
        self._note_scheduled = self.root.after(400, self._broadcast_notes)
        self.notepad.edit_modified(False)

    def _save_note(self, text):
        try:
            with open(self.note_file, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError:
            pass

    def _broadcast_notes(self):
        self._note_scheduled = None
        text = self.notepad.get("1.0", "end-1c")
        self.note_version += 1
        self._save_note(text)
        name = self.name_holder["name"]
        targets = sorted(set(self.devices) | set(self.peers))
        errors = []
        sent = 0
        for t in targets:
            try:
                send_notepad(t, name, text, self.note_version)
                sent += 1
            except OSError as e:
                errors.append(f"{t}: {e}")
        if errors:
            self.note_status.config(
                text=f"Отправлено {sent}, ошибки: " + "; ".join(errors))
        else:
            self.note_status.config(
                text=f"Сохранено и отправлено ({sent} устройств)")

    def _apply_note(self, ip, name, text, version):
        self._note_applying = True
        self.notepad.delete("1.0", "end")
        self.notepad.insert("1.0", text)
        self.notepad.edit_modified(False)
        self._note_applying = False
        self.note_version = version
        self._save_note(text)
        self.note_status.config(text=f"Получено от {name} ({ip})")

    def _notify(self, title, text):
        if self.dnd:
            return
        try:
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.configure(bg="#252526")
            w, h = 300, 84
            x = win.winfo_screenwidth() - w - 20
            y = win.winfo_screenheight() - h - 60
            win.geometry(f"{w}x{h}+{x}+{y}")
            tk.Label(win, text=title, bg="#252526", fg="white",
                     font=("Segoe UI", 10, "bold"),
                     anchor="w").pack(fill="x", padx=10, pady=(8, 2))
            tk.Label(win, text=text, bg="#252526", fg="#cccccc",
                     font=("Segoe UI", 9), anchor="w", justify="left",
                     wraplength=w - 20).pack(fill="x", padx=10)
            win.after(5000, win.destroy)
        except tk.TclError:
            pass

    def _setup_tray(self):
        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            self._log("Трей недоступен — установи: pip install pystray pillow")
            return
        img = Image.new("RGB", (64, 64), (30, 120, 200))
        draw = ImageDraw.Draw(img)
        draw.rectangle([10, 10, 54, 54], outline="white", width=4)
        draw.text((24, 22), "L", fill="white")
        menu = pystray.Menu(
            pystray.MenuItem("Открыть",
                             lambda icon, item: self.tray_queue.put("show")),
            pystray.MenuItem("Выход",
                             lambda icon, item: self.tray_queue.put("quit")),
        )
        try:
            self.tray = pystray.Icon("lanbase", img,
                                     f"{APP_NAME} v{APP_VERSION}", menu)
            threading.Thread(target=self.tray.run, daemon=True).start()
            self._log("Окно закрывается в трей: значок «L» рядом с часами")
        except Exception:
            self.tray = None

    def _tray_show(self):
        self.root.deiconify()
        self.root.lift()

    def _real_quit(self):
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.stop_event.set()
        self._save_note(self.notepad.get("1.0", "end-1c"))
        self.root.destroy()

    def _poll(self):
        try:
            while True:
                cmd = self.tray_queue.get_nowait()
                if cmd == "show":
                    self._tray_show()
                elif cmd == "quit":
                    self._real_quit()
        except queue.Empty:
            pass
        try:
            while True:
                self._log(self.log_queue.get_nowait())
        except queue.Empty:
            pass
        try:
            while True:
                ip, name, text = self.chat_queue.get_nowait()
                self._chat_add(ip, name, text)
                if ip != "!":
                    self._notify("Сообщение в чате",
                                 f"{name}: {text[:80]}")
        except queue.Empty:
            pass
        try:
            while True:
                stamp, name, ip, path = self.inbox_queue.get_nowait()
                iid = str(self._inbox_counter)
                self._inbox_counter += 1
                self.inbox_paths[iid] = path
                self.inbox_tree.insert("", "end", iid=iid,
                                       values=(stamp, name, ip))
                self._notify("Файл принят", f"{name}\nот {ip}")
        except queue.Empty:
            pass
        try:
            while True:
                ip, name, text, version = self.notes_queue.get_nowait()
                if ip == "!":
                    self.note_status.config(text=text)
                    continue
                if version > self.note_version:
                    self._apply_note(ip, name, text, version)
        except queue.Empty:
            pass
        self._status_tick += 1
        if self._status_tick % 7 == 0:
            self._update_statuses()
        self.root.after(150, self._poll)

    def _chat_add(self, ip, name, text):
        stamp = time.strftime("%H:%M")
        self.chat.config(state="normal")
        self.chat.insert("end", f"[{stamp}] {name} ({ip}): {text}\n")
        self.chat.see("end")
        self.chat.config(state="disabled")

    def _log(self, text):
        self.log.config(state="normal")
        self.log.insert("end", f"[{time.strftime('%H:%M:%S')}] {text}\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def _on_close(self):
        if self.tray is not None:
            self.root.withdraw()
            return
        self._real_quit()


def main():
    root = tk.Tk()
    style = ttk.Style()
    if "vista" in style.theme_names():
        style.theme_use("vista")
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()