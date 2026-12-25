import json
import socket
import threading


class LanSyncServer:
    """
    Optional local-network (LAN) TCP JSON bridge allowing an authenticated
    Android Hey companion on the same Wi-Fi to invoke allow-listed commands
    or send dictated text to the active Windows application.
    """

    def __init__(self, get_cfg, on_command, on_dictate=None):
        self.get_cfg = get_cfg
        self.on_command = on_command
        self.on_dictate = on_dictate
        self._running = False
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def start(self):
        cfg = self.get_cfg()
        if not cfg.get("lan_sync_enabled") or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def _serve(self):
        port = int(self.get_cfg().get("lan_sync_port", 48251))
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("0.0.0.0", port))
            srv.listen(5)
            srv.settimeout(1.0)
            self._sock = srv
            while self._running:
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except Exception:
                    break
                threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()
        except Exception:
            pass
        finally:
            self._running = False

    def _handle_client(self, conn: socket.socket):
        try:
            conn.settimeout(4.0)
            data = conn.recv(4096).decode("utf-8", errors="ignore").strip()
            if not data:
                return
            req = json.loads(data.splitlines()[0])
            expected_token = str(self.get_cfg().get("lan_pairing_token", "")).strip()
            if not expected_token or str(req.get("token", "")).strip() != expected_token:
                resp = {"ok": False, "reply": "Unauthorized pairing PIN."}
            else:
                req_type = str(req.get("type", "command")).strip().lower()
                cmd_text = str(req.get("text", "")).strip()
                if not cmd_text:
                    resp = {"ok": False, "reply": "Empty request text."}
                elif req_type == "dictate":
                    if self.on_dictate:
                        res = self.on_dictate(cmd_text)
                        resp = {"ok": bool(res.get("ok")), "reply": res.get("reply", "Inserted.")}
                    else:
                        resp = {"ok": False, "reply": "Remote dictation is not enabled."}
                else:
                    res = self.on_command(cmd_text)
                    resp = {"ok": bool(res.get("ok")), "reply": res.get("reply", "Done.")}
            conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass


def get_all_lan_ips() -> list[str]:
    ips: list[str] = []
    try:
        import psutil
        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                if getattr(a.family, "name", "") == "AF_INET":
                    addr = a.address
                    if addr and not addr.startswith(("127.", "169.254.")):
                        ips.append(addr)
    except Exception:
        pass
    if not ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            if ip:
                ips.append(ip)
        except Exception:
            pass
    return list(dict.fromkeys(ips)) or ["127.0.0.1"]


def get_local_lan_ip() -> str:
    return get_all_lan_ips()[0]
