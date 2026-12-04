# -*- coding: utf-8 -*-
"""住宅IP配置工作台本地 HTTP 服务 v3.0 (server.py)"""
from __future__ import annotations

import argparse
import json
import os
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import core
import manual_builder
import speed_finder

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


class WorkbenchHandler(BaseHTTPRequestHandler):
    server_version = "HomeportWorkbench/3.0"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _send_json(self, status: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/ping":
            self._send_json(200, {"ok": True, "pid": os.getpid()})
            return

        if path == "/api/state":
            try:
                self._send_json(200, {"ok": True, **core.read_current_config(), "profiles": speed_finder.list_clash_profiles_public()})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/profiles":
            try:
                self._send_json(200, {"ok": True, "profiles": speed_finder.list_clash_profiles_public()})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/live-check":
            try:
                self._send_json(200, {"ok": True, **core.live_status_check()})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/dns-bench":
            try:
                self._send_json(200, {"ok": True, **core.benchmark_dns_servers()})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/qrcode.min.js":
            qr_file = STATIC_DIR / "qrcode.min.js"
            if not qr_file.exists():
                self._send_json(404, {"ok": False, "error": "qrcode.min.js missing"})
                return
            data = qr_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        if path in ("/", "/index.html"):
            html_file = STATIC_DIR / "index.html"
            if not html_file.exists():
                self._send_json(404, {"ok": False, "error": "index.html missing"})
                return
            data = html_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        self._send_json(404, {"ok": False, "error": f"Not found: {path}"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/shutdown":
            self._send_json(200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        try:
            payload = self._read_body()
            if path == "/api/parse":
                res = core.parse_proxy_string(str(payload.get("raw") or ""))
                self._send_json(200, {"ok": True, "parsed": res})
                return

            if path == "/api/speed-benchmark":
                scope = str(payload.get("scope") or "all")
                max_per = int(payload.get("max_per_profile") or 6)
                top_cnt = int(payload.get("top_speed_count") or 6)
                res = speed_finder.benchmark_relay_speeds(scope=scope, max_per_profile=max_per, top_speed_count=top_cnt)
                self._send_json(200, {"ok": True, **res})
                return

            if path == "/api/switch-mode":
                mode = str(payload.get("mode") or "smart")
                res = core.switch_routing_mode(mode)
                self._send_json(200, {"ok": True, "result": res})
                return

            if path == "/api/apply-rules":
                res = core.apply_rules_fast(
                    presets=payload.get("presets") if isinstance(payload.get("presets"), dict) else None,
                    exempt_antigravity=payload.get("exempt_antigravity") if "exempt_antigravity" in payload else None,
                    custom_domains=payload.get("custom_domains") if "custom_domains" in payload else None,
                    dns_profile=payload.get("dns_profile") if "dns_profile" in payload else None,
                )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "result": res,
                        "state": res.get("state") or {},
                        "live_group": res.get("live") or {},
                    },
                )
                return

            if path == "/api/switch-relay":
                p_uid = str(payload.get("profile_uid") or "")
                n_name = str(payload.get("node_name") or "")
                res = speed_finder.switch_relay_node(profile_uid=p_uid, node_name=n_name)
                self._send_json(200, {"ok": True, "result": res})
                return

            if path == "/api/audit":
                res = core.audit_ip(
                    server=str(payload.get("server") or ""),
                    port=int(payload.get("port") or 0),
                    username=str(payload.get("username") or ""),
                    password=str(payload.get("password") or ""),
                )
                self._send_json(200, {"ok": True, "audit": res})
                return

            if path == "/api/export":
                res = core.generate_client_exports(
                    slots=payload.get("slots") or [],
                    presets=payload.get("presets") or None,
                    exempt_antigravity=bool(payload.get("exempt_antigravity", False)),
                    active_slot=int(payload.get("active_slot") or 1),
                    custom_domains=payload.get("custom_domains"),
                )
                self._send_json(200, {"ok": True, "exports": res})
                return

            if path == "/api/open-manual":
                res = manual_builder.open_manual_docx(
                    slots=payload.get("slots") or None,
                    presets=payload.get("presets") or None,
                    exempt_antigravity=payload.get("exempt_antigravity"),
                    active_slot=int(payload.get("active_slot") or 1) if payload.get("active_slot") else None,
                    custom_domains=payload.get("custom_domains"),
                    target_dir=payload.get("target_dir") or str(manual_builder.DEFAULT_BUNDLE_DIR),
                    dry_run=bool(payload.get("dry_run", False)),
                )
                self._send_json(200, {"ok": True, **res})
                return

            if path == "/api/export-docx":
                exps = core.generate_client_exports(
                    slots=payload.get("slots") or [],
                    presets=payload.get("presets") or None,
                    exempt_antigravity=bool(payload.get("exempt_antigravity", False)),
                    active_slot=int(payload.get("active_slot") or 1),
                    custom_domains=payload.get("custom_domains"),
                )
                docx_bytes = manual_builder.build_manual_docx_bytes(exps)
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                self.send_header("Content-Length", str(len(docx_bytes)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(docx_bytes)
                return

            if path == "/api/sync-bundle":
                target_dir = payload.get("target_dir") or str(manual_builder.DEFAULT_BUNDLE_DIR)
                sync_res = manual_builder.sync_bundle_to_dir(
                    slots=payload.get("slots") or None,
                    presets=payload.get("presets") or None,
                    exempt_antigravity=payload.get("exempt_antigravity"),
                    active_slot=int(payload.get("active_slot") or 1) if payload.get("active_slot") else None,
                    custom_domains=payload.get("custom_domains"),
                    target_dir=target_dir,
                )
                self._send_json(200, {"ok": True, **sync_res})
                return

            if path == "/api/apply":
                res = core.apply_to_clash_verge(
                    slots=payload.get("slots") or [],
                    presets=payload.get("presets") or None,
                    exempt_antigravity=bool(payload.get("exempt_antigravity", False)),
                    active_slot=int(payload.get("active_slot") or 1),
                    custom_domains=payload.get("custom_domains"),
                    dns_profile=payload.get("dns_profile") if "dns_profile" in payload else None,
                )
                bundle_synced = None
                if manual_builder.DEFAULT_BUNDLE_DIR.exists():
                    bundle_synced = manual_builder.sync_bundle_to_dir(
                        slots=payload.get("slots") or None,
                        presets=payload.get("presets") or None,
                        exempt_antigravity=bool(payload.get("exempt_antigravity", False)),
                        active_slot=int(payload.get("active_slot") or 1),
                        custom_domains=payload.get("custom_domains"),
                    )
                self._send_json(200, {"ok": True, "result": res, "bundle": bundle_synced, **core.read_current_config()})
                return

            if path == "/api/restore":
                res = core.restore_clash_original()
                self._send_json(200, {"ok": True, "result": res, **core.read_current_config()})
                return

            if path == "/api/switch-exit":
                target = str(payload.get("target") or "").strip()
                if not target:
                    raise ValueError("缺少要切换的目标出口名称")
                res = core.switch_live_exit(target)
                self._send_json(200, {"ok": True, **res})
                return

            self._send_json(404, {"ok": False, "error": f"Unknown endpoint: {path}"})
        except Exception as exc:
            self._send_json(400, {"ok": False, "error": str(exc), "trace": traceback.format_exc()[-400:]})


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18836)
    args = parser.parse_args()

    core.ensure_data_dir()
    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), WorkbenchHandler)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
