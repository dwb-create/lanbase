# -*- coding: utf-8 -*-
import json
import os
import queue
import shutil
import socket
import threading
import time

import lanbase as lt

HERE = os.path.dirname(os.path.abspath(__file__))
dest = os.path.join(HERE, "_test_dest")
src = os.path.join(HERE, "_test_src")
for d in (src, dest):
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d, exist_ok=True)
with open(os.path.join(src, "a.txt"), "w") as f:
    f.write("hello")
os.makedirs(os.path.join(src, "sub"), exist_ok=True)
with open(os.path.join(src, "sub", "b.bin"), "wb") as f:
    f.write(os.urandom(1000))

stop = threading.Event()
logs = queue.Queue()
inbox = queue.Queue()
chat_q = queue.Queue()
notes_q = queue.Queue()
peers = {}

threading.Thread(target=lt.sync_agent,
                 args=(dest, stop, logs, inbox), daemon=True).start()
threading.Thread(target=lt.discovery_listener,
                 args=(stop, peers, {"name": "TestPC"}), daemon=True).start()
threading.Thread(target=lt.chat_listener,
                 args=(stop, chat_q), daemon=True).start()
threading.Thread(target=lt.notepad_listener,
                 args=(stop, notes_q), daemon=True).start()
time.sleep(0.5)

# discovery: скан напрямую на localhost + запись в peers
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.settimeout(2)
s.sendto(json.dumps({"magic": lt.MAGIC}).encode(), ("127.0.0.1", lt.DISCOVER_PORT))
data, addr = s.recvfrom(2048)
msg = json.loads(data.decode())
assert msg["magic"] == lt.MAGIC and "name" in msg and "ip" in msg, msg
assert len(peers) == 1, peers
print("DISCOVERY OK:", msg)

# presence: сообщение не требует ответа, но записывается в peers
s.sendto(json.dumps({"magic": lt.MAGIC, "name": "Peer1", "ip": "10.0.0.9",
                     "presence": True}).encode(),
         ("127.0.0.1", lt.DISCOVER_PORT))
s.settimeout(0.5)
try:
    s.recvfrom(2048)
    raise AssertionError("на presence не должен приходить ответ")
except socket.timeout:
    pass
s.close()
assert "10.0.0.9" in peers, peers
print("PRESENCE OK:", peers)

# sync: manifest + push + входящие
m = lt.request_manifest("127.0.0.1", lt.SYNC_PORT)
assert m == {}, m
lt.push_folder("127.0.0.1", lt.SYNC_PORT, src, dest, logs, lambda p: None)
time.sleep(0.3)
pushed = lt.scan_manifest(dest)
assert set(pushed) == {"a.txt", os.path.join("sub", "b.bin")}, pushed
with open(os.path.join(dest, "sub", "b.bin"), "rb") as f:
    assert f.read() == open(os.path.join(src, "sub", "b.bin"), "rb").read()
inbox_items = []
while not inbox.empty():
    inbox_items.append(inbox.get_nowait())
assert len(inbox_items) == 2, inbox_items
assert inbox_items[0][3].startswith(dest), inbox_items
print("SYNC + INBOX OK:", [i[1] for i in inbox_items])

# повторный push: ничего не меняется
lt.push_folder("127.0.0.1", lt.SYNC_PORT, src, dest, logs, lambda p: None)
time.sleep(0.3)
assert inbox.empty(), "повторный push не должен ничего писать во входящие"
print("NO-OP SYNC OK")

# изменение файла -> отправляется только он
time.sleep(1.1)
with open(os.path.join(src, "a.txt"), "w") as f:
    f.write("changed")
lt.push_folder("127.0.0.1", lt.SYNC_PORT, src, dest, logs, lambda p: None)
time.sleep(0.3)
assert open(os.path.join(dest, "a.txt")).read() == "changed"
assert inbox.qsize() == 1, inbox.qsize()
print("DIFF SYNC OK")

# быстрая передача файла
test_file = os.path.join(src, "picture.png")
with open(test_file, "wb") as f:
    f.write(os.urandom(5000))
lt.send_file_to("127.0.0.1", lt.SYNC_PORT, test_file, logs)
time.sleep(0.3)
with open(os.path.join(dest, "picture.png"), "rb") as f:
    assert f.read() == open(test_file, "rb").read()
assert inbox.qsize() == 2, inbox.qsize()
print("PUTFILE + INBOX OK")

# чат
lt.send_chat("127.0.0.1", "Tester", "привет")
ip, name, text = chat_q.get(timeout=3)
assert name == "Tester" and text == "привет", (ip, name, text)
print("CHAT OK")

# общий блокнот
lt.send_notepad("127.0.0.1", "Tester", "совместный текст", 7)
ip, name, text, version = notes_q.get(timeout=3)
assert (name, text, version) == ("Tester", "совместный текст", 7), (ip, name, text, version)
print("NOTEPAD OK")

# настройки: roundtrip
lt.save_settings({"name": "Мой ПК"})
assert lt.load_settings() == {"name": "Мой ПК"}
os.remove(lt.SETTINGS_FILE)
assert lt.load_settings() == {}
print("SETTINGS OK")

# поиск игровых серверов: открыт и закрыт порт
srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.bind(("127.0.0.1", 0)); srv.listen(1)
port = srv.getsockname()[1]
assert lt.scan_games("127.0.0.1", {port: "TestGame"}) == [f"TestGame:{port}"]
assert lt.scan_games("127.0.0.1", {1: "Close"}) == []
srv.close()
print("GAME SCAN OK")

while not logs.empty():
    print("LOG:", logs.get_nowait())
stop.set()
print("ALL TESTS PASSED")