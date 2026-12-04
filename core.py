# -*- coding: utf-8 -*-
r"""住宅IP配置工作台核心引擎 v3.0 (core.py) —— 极简双层架构 + 命名管道强校验热重载

核心改进：
1. 移除多余的 `🪜住宅中转` 组：住宅出口底层 `dialer-proxy` 直接跟随机场主选择组（`🔰 选择节点` / `🚀 节点选择`），
   平时在 `🔰 选择节点` 里选哪个快节点，普通网站与住宅中转就共用哪个快节点；
2. 顶层仅保留一个清爽的 `🏠住宅出口` 组（含 1号美国主力、2号日本出口、以及末尾跟随普通机场开关），支持在工作台或 Clash 面板 0.1s 秒切；
3. 修复 Windows 命名管道 `os.path.exists(r"\\.\pipe\...")` 返回 False 导致跳过热重载的 Bug：
   直接读写命名管道传入完整 `payload` YAML，并立刻 `GET /proxies/🏠住宅出口` 真回读断言新 IP 已写入内核内存，且自动切换到目标激活出口。
"""
from __future__ import annotations

import base64
import concurrent.futures
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import yaml

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_YAML_DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)


def _yaml_load(text: str) -> Any:
    return yaml.load(text, Loader=_YAML_LOADER)


def _yaml_dump(obj: Any) -> str:
    return yaml.dump(obj, Dumper=_YAML_DUMPER, allow_unicode=True, sort_keys=False)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STATE_FILE = DATA_DIR / "workbench_state.json"
HISTORY_FILE = DATA_DIR / "history.json"

CLASH_DIR = Path(os.path.expandvars(r"%APPDATA%\io.github.clash-verge-rev.clash-verge-rev"))
SCRIPT_JS_PATH = CLASH_DIR / "profiles" / "Script.js"
PROFILES_YAML_PATH = CLASH_DIR / "profiles.yaml"
CLASH_VERGE_YAML_PATH = CLASH_DIR / "clash-verge.yaml"


def _find_mihomo_exe() -> Path:
    env_p = os.environ.get("CLASH_MIHOMO_EXE", "").strip()
    if env_p and Path(env_p).exists():
        return Path(env_p)
    for name in ("verge-mihomo", "mihomo"):
        found = shutil.which(name)
        if found:
            return Path(found)
    candidates = [
        Path(os.path.expandvars(r"%ProgramFiles%\Clash Verge\verge-mihomo.exe")),
        Path(os.path.expandvars(r"%LocalAppData%\Programs\Clash Verge\verge-mihomo.exe")),
        Path(os.path.expandvars(r"%ProgramFiles(x86)%\Clash Verge\verge-mihomo.exe")),
    ]
    for drive in ("C", "D", "E", "F"):
        candidates.append(Path(f"{drive}:\\program\\Clash Verge\\verge-mihomo.exe"))
        candidates.append(Path(f"{drive}:\\Clash Verge\\verge-mihomo.exe"))
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


MIHOMO_EXE = _find_mihomo_exe()
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

EXIT_GROUP = "🏠住宅出口"
VALID_ROUTING_MODES = ("smart", "global_proxy", "global_residential")

EU_COUNTRIES = {
    "Germany", "France", "Netherlands", "Spain", "Italy", "Poland", "Sweden",
    "Belgium", "Austria", "Ireland", "Finland", "Portugal", "Denmark", "Czechia",
}

DEFAULT_PRESETS = {
    "claude": True,
    "google": True,
    "openai": True,
    "twitter": True,
    "stripe": True,
    "ipcheck": True,
}

DEFAULT_DNS_PROFILE = "dual_doh"
DNS_PROFILES: dict[str, dict[str, Any]] = {
    "dual_doh": {
        "key": "dual_doh",
        "label": "阿里 + 腾讯双加密 DoH（默认双活）",
        "desc": "国内 223.5.5.5 + 1.12.12.12 并发竞速（一家波动另一家自动兜底），海外 Google 8.8.8.8 + CF 1.1.1.1",
        "default_nameserver": ["223.6.6.6", "119.29.29.29"],
        "domestic": ["https://223.5.5.5/dns-query", "https://1.12.12.12/dns-query"],
        "overseas": ["https://8.8.8.8/dns-query", "https://1.1.1.1/dns-query"],
    },
    "tencent_only": {
        "key": "tencent_only",
        "label": "纯腾讯 DNSPod DoH（彻底避开阿里云）",
        "desc": "国内 1.12.12.12 + 120.53.53.53 加密 DoH，完全不走阿里云 DNS；海外 Google 8.8.8.8 + CF 1.1.1.1",
        "default_nameserver": ["119.29.29.29", "180.76.76.76"],
        "domestic": ["https://1.12.12.12/dns-query", "https://120.53.53.53/dns-query"],
        "overseas": ["https://8.8.8.8/dns-query", "https://1.1.1.1/dns-query"],
    },
    "fast_udp_cn": {
        "key": "fast_udp_cn",
        "label": "国内极速 UDP 腾讯+百度（校园网防卡顿）",
        "desc": "国内直连走 119.29.29.29 + 180.76.76.76 低延迟 UDP（~40ms，校园网对 443 DoH 限流时最快）；海外仍加密",
        "default_nameserver": ["119.29.29.29", "180.76.76.76"],
        "domestic": ["119.29.29.29", "180.76.76.76"],
        "overseas": ["https://8.8.8.8/dns-query", "https://1.1.1.1/dns-query"],
    },
    "google_stable": {
        "key": "google_stable",
        "label": "海外仅 Google DoH（避开 CF 抖动 + 腾讯优先）",
        "desc": "国内腾讯 1.12.12.12 优先 + 阿里兜底，海外仅走 Google 8.8.8.8 DoH（剔除高抖动 Cloudflare 1.1.1.1）",
        "default_nameserver": ["119.29.29.29", "223.6.6.6"],
        "domestic": ["https://1.12.12.12/dns-query", "https://223.5.5.5/dns-query"],
        "overseas": ["https://8.8.8.8/dns-query"],
    },
}


def resolve_dns_profile(profile_key: str | None) -> tuple[str, dict[str, Any]]:
    k = str(profile_key or "").strip()
    if k in DNS_PROFILES:
        return k, DNS_PROFILES[k]
    return DEFAULT_DNS_PROFILE, DNS_PROFILES[DEFAULT_DNS_PROFILE]


def list_dns_profiles_public() -> list[dict[str, Any]]:
    return [
        {
            "key": v["key"],
            "label": v["label"],
            "desc": v["desc"],
            "default_nameserver": list(v["default_nameserver"]),
            "domestic": list(v["domestic"]),
            "overseas": list(v["overseas"]),
        }
        for v in DNS_PROFILES.values()
    ]


def benchmark_dns_servers() -> dict[str, Any]:
    """并发实测主流国内 UDP/DoH 与海外 RFC 8484 DoH 解析延迟与成功率（约 1.2 秒返回）。"""
    import struct

    mp = _get_clash_mixed_port()

    def _build_b64(domain: str) -> str:
        qname = b"".join(bytes([len(p)]) + p.encode() for p in domain.split(".")) + b"\x00"
        pkt = struct.pack("!H", 0x0000) + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + qname + b"\x00\x01\x00\x01"
        return base64.urlsafe_b64encode(pkt).decode().rstrip("=")

    def _probe_udp(name: str, ip: str, group: str) -> dict[str, Any]:
        qname = b"".join(bytes([len(p)]) + p.encode() for p in "www.baidu.com".split(".")) + b"\x00"
        times: list[float] = []
        for idx in range(3):
            pkt = struct.pack("!H", 0x2200 + idx) + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + qname + b"\x00\x01\x00\x01"
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(1.8)
            t0 = time.perf_counter()
            try:
                s.sendto(pkt, (ip, 53))
                data, _ = s.recvfrom(512)
                if len(data) >= 12:
                    times.append((time.perf_counter() - t0) * 1000.0)
            except Exception:
                pass
            finally:
                s.close()
        return {
            "name": name,
            "target": ip,
            "group": group,
            "ok_count": len(times),
            "total": 3,
            "avg_ms": round(sum(times) / len(times), 1) if times else None,
            "max_ms": round(max(times), 1) if times else None,
        }

    def _probe_doh(name: str, url: str, group: str, via_proxy: bool) -> dict[str, Any]:
        b64 = _build_b64("www.google.com" if via_proxy else "www.taobao.com")
        times: list[float] = []
        for _ in range(3):
            args = [
                "curl.exe", "-sS", "-o", "NUL", "-w", "%{http_code} %{time_total}",
                "--max-time", "3.2", "-H", "accept: application/dns-message",
            ]
            args += (["-x", f"http://127.0.0.1:{mp}"] if via_proxy else ["--noproxy", "*"])
            args.append(f"{url}?dns={b64}")
            r = subprocess.run(args, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
            parts = r.stdout.strip().split()
            if r.returncode == 0 and len(parts) == 2 and parts[0] == "200":
                times.append(float(parts[1]) * 1000.0)
        return {
            "name": name,
            "target": url,
            "group": group,
            "ok_count": len(times),
            "total": 3,
            "avg_ms": round(sum(times) / len(times), 1) if times else None,
            "max_ms": round(max(times), 1) if times else None,
        }

    tasks = [
        ("udp", "阿里 UDP (223.6.6.6)", "223.6.6.6", "domestic_udp", False),
        ("udp", "腾讯 UDP (119.29.29.29)", "119.29.29.29", "domestic_udp", False),
        ("udp", "百度 UDP (180.76.76.76)", "180.76.76.76", "domestic_udp", False),
        ("doh", "阿里 DoH (223.5.5.5)", "https://223.5.5.5/dns-query", "domestic_doh", False),
        ("doh", "腾讯 DoH (1.12.12.12)", "https://1.12.12.12/dns-query", "domestic_doh", False),
        ("doh", "Google DoH (8.8.8.8)", "https://8.8.8.8/dns-query", "overseas_doh", True),
        ("doh", "Cloudflare DoH (1.1.1.1)", "https://1.1.1.1/dns-query", "overseas_doh", True),
    ]
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(tasks)) as ex:
        futs = [
            ex.submit(_probe_udp, nm, tgt, grp) if kind == "udp" else ex.submit(_probe_doh, nm, tgt, grp, via_px)
            for kind, nm, tgt, grp, via_px in tasks
        ]
        for fut in futs:
            results.append(fut.result())

    by_target = {r["target"]: r for r in results}
    ali_ok = (by_target.get("https://223.5.5.5/dns-query") or {}).get("ok_count", 0)
    tx_ok = (by_target.get("https://1.12.12.12/dns-query") or {}).get("ok_count", 0)
    gg_ms = (by_target.get("https://8.8.8.8/dns-query") or {}).get("avg_ms")
    cf_ms = (by_target.get("https://1.1.1.1/dns-query") or {}).get("avg_ms")
    if ali_ok == 0 and tx_ok > 0:
        rec_key = "tencent_only"
        rec_reason = "实测阿里 DoH 当前不可用，建议切至「纯腾讯 DNSPod DoH」"
    elif tx_ok == 0 and ali_ok == 0:
        rec_key = "fast_udp_cn"
        rec_reason = "实测国内加密 DoH 均受限，建议切至「国内极速 UDP 腾讯+百度」"
    elif gg_ms is not None and (cf_ms is None or cf_ms > gg_ms * 1.6):
        rec_key = "google_stable"
        rec_reason = f"海外 Google DoH ({gg_ms}ms) 显著稳于 Cloudflare ({cf_ms or '超时'}ms)，建议「海外仅 Google DoH」"
    else:
        rec_key = "dual_doh"
        rec_reason = "国内阿里与腾讯 DoH 均健康，保持「阿里+腾讯双加密双活」容灾最优"
    return {
        "items": results,
        "recommended_profile": rec_key,
        "recommended_label": DNS_PROFILES[rec_key]["label"],
        "recommended_reason": rec_reason,
    }


def ensure_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not STATE_FILE.exists():
        init_state = {
            "takeover_enabled": False,
            "routing_mode": "smart",
            "active_slot": 1,
            "slots": [
                {
                    "id": "slot1",
                    "enabled": True,
                    "label": "🇺🇸 美国主力",
                    "server": "",
                    "port": 0,
                    "username": "",
                    "password": "",
                    "type": "socks5",
                },
                {
                    "id": "slot2",
                    "enabled": False,
                    "label": "🇯🇵 日本出口",
                    "server": "",
                    "port": 0,
                    "username": "",
                    "password": "",
                    "type": "socks5",
                },
            ],
            "exempt_antigravity": False,
            "presets": dict(DEFAULT_PRESETS),
            "custom_domains": [],
            "dns_profile": DEFAULT_DNS_PROFILE,
        }
        STATE_FILE.write_text(json.dumps(init_state, ensure_ascii=False, indent=2), encoding="utf-8")

    if not HISTORY_FILE.exists():
        HISTORY_FILE.write_text("[]", encoding="utf-8")


def parse_proxy_string(raw: str) -> dict[str, Any]:
    """解析整串代理：支持 scheme://user:pass@host:port、user:pass@host:port、host:port:user:pass。"""
    s = (raw or "").strip()
    if not s:
        raise ValueError("代理字符串为空")

    proto = "socks5"
    m_scheme = re.match(r"^(socks5h?|http|https)://(.+)$", s, re.I)
    if m_scheme:
        proto = "socks5" if m_scheme.group(1).lower().startswith("socks") else "http"
        s = m_scheme.group(2).strip()

    if "@" in s:
        auth_part, host_part = s.rsplit("@", 1)
        if ":" not in auth_part or ":" not in host_part:
            raise ValueError("无法识别 user:pass@host:port 格式")
        username, password = auth_part.split(":", 1)
        server, port_str = host_part.rsplit(":", 1)
        return {
            "type": proto,
            "server": server.strip(),
            "port": int(port_str.strip()),
            "username": username.strip(),
            "password": password.strip(),
        }

    parts = [p.strip() for p in s.split(":")]
    if len(parts) == 4:
        return {
            "type": proto,
            "server": parts[0],
            "port": int(parts[1]),
            "username": parts[2],
            "password": parts[3],
        }
    if len(parts) == 2:
        return {
            "type": proto,
            "server": parts[0],
            "port": int(parts[1]),
            "username": "",
            "password": "",
        }
    raise ValueError("支持格式：IP:端口:用户名:密码 或 用户名:密码@IP:端口")


_PIPE_CACHE: tuple[int, int, str, str] = (0, 0, "", "")


def _get_pipe_and_secret() -> tuple[str, str]:
    global _PIPE_CACHE
    if not CLASH_VERGE_YAML_PATH.exists():
        return ("", "")
    try:
        st = CLASH_VERGE_YAML_PATH.stat()
        if _PIPE_CACHE[0] == st.st_mtime_ns and _PIPE_CACHE[1] == st.st_size and _PIPE_CACHE[2]:
            return (_PIPE_CACHE[2], _PIPE_CACHE[3])
        cv = _yaml_load(CLASH_VERGE_YAML_PATH.read_text(encoding="utf-8", errors="replace")) or {}
        pipe_val = str(cv.get("external-controller-pipe") or "")
        sec_val = str(cv.get("secret") or "")
        _PIPE_CACHE = (st.st_mtime_ns, st.st_size, pipe_val, sec_val)
        return (pipe_val, sec_val)
    except Exception:
        return ("", "")


def _pipe_request(method: str, path: str, body_bytes: bytes = b"") -> tuple[int, str]:
    """直接读写 Windows 命名管道（严禁预先调 os.path.exists 以免误判 False 或吞掉管道实例）。"""
    pipe_path, secret = _get_pipe_and_secret()
    if not pipe_path:
        raise RuntimeError("未在 clash-verge.yaml 中找到 external-controller-pipe")

    headers = [
        f"{method} {path} HTTP/1.1",
        "Host: localhost",
        "Connection: close",
    ]
    if secret:
        headers.append(f"Authorization: Bearer {secret}")
    if body_bytes:
        headers.append("Content-Type: application/json")
        headers.append(f"Content-Length: {len(body_bytes)}")

    req = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + body_bytes
    with open(pipe_path, "r+b", buffering=0) as pf:
        pf.write(req)
        chunks: list[bytes] = []
        while True:
            c = pf.read(65536)
            if not c:
                break
            chunks.append(c)

    raw_bytes = b"".join(chunks)
    head_b, _, body_b = raw_bytes.partition(b"\r\n\r\n")
    head = head_b.decode("utf-8", errors="replace")
    if "transfer-encoding: chunked" in head.lower():
        decoded_parts: list[bytes] = []
        pos = 0
        while pos < len(body_b):
            rn = body_b.find(b"\r\n", pos)
            if rn == -1:
                break
            sz_hex = body_b[pos:rn].split(b";", 1)[0].strip()
            if not sz_hex:
                pos = rn + 2
                continue
            try:
                chunk_len = int(sz_hex, 16)
            except ValueError:
                break
            if chunk_len == 0:
                break
            start = rn + 2
            decoded_parts.append(body_b[start : start + chunk_len])
            pos = start + chunk_len + 2
        body = b"".join(decoded_parts).decode("utf-8", errors="replace")
    else:
        body = body_b.decode("utf-8", errors="replace")
    status_line = head.splitlines()[0] if head else ""
    m_code = re.search(r"HTTP/\d\.\d\s+(\d+)", status_line)
    code = int(m_code.group(1)) if m_code else 0
    return (code, body)


def _get_live_clash_mode() -> str:
    try:
        code, body = _pipe_request("GET", "/configs")
        if code == 200 and body.strip().startswith("{"):
            return str(json.loads(body).get("mode") or "rule").lower()
    except Exception:
        pass
    return "rule"


def _ensure_rule_mode_live() -> None:
    """确保运行中 Clash 内核与 clash-verge.yaml 处于 rule 规则模式（防止误点 Global 全局模式绕过全部分流规则）。"""
    if _get_live_clash_mode() != "rule":
        _pipe_request("PATCH", "/configs", json.dumps({"mode": "rule"}).encode("utf-8"))
    if CLASH_VERGE_YAML_PATH.exists():
        try:
            cv = yaml.safe_load(CLASH_VERGE_YAML_PATH.read_text(encoding="utf-8", errors="replace")) or {}
            if str(cv.get("mode") or "").lower() != "rule":
                cv["mode"] = "rule"
                CLASH_VERGE_YAML_PATH.write_text("# Generated by Clash Verge\n\n" + yaml.safe_dump(cv, allow_unicode=True, sort_keys=False), encoding="utf-8", newline="\n")
        except Exception:
            pass


def _read_saved_routing_mode() -> str:
    try:
        if STATE_FILE.exists():
            m = str((json.loads(STATE_FILE.read_text(encoding="utf-8")) or {}).get("routing_mode") or "smart")
            if m in VALID_ROUTING_MODES:
                return m
    except Exception:
        pass
    return "smart"


PREFERRED_MAIN_GROUPS = (
    "🔰 选择节点",
    "🚀 节点选择",
    "节点选择",
    "🚀 手动切换",
    "🌍 选择节点",
    "🐱 节点选择",
    "手动切换",
    "Proxy",
    "PROXY",
)


def detect_live_main_group(all_proxies: dict[str, Any], exit_all: list[str] | None = None) -> str:
    """确定性识别任意机场的主节点选择组（零硬编码机场名，换新机场自动适配）。"""
    if exit_all:
        for opt in exit_all:
            s = str(opt or "")
            if s and not s.startswith("🏠") and s not in ("DIRECT", "REJECT", "GLOBAL") and s in all_proxies:
                if str((all_proxies.get(s) or {}).get("type") or "").lower() == "selector":
                    return s
    for gname in PREFERRED_MAIN_GROUPS:
        if gname in all_proxies and str((all_proxies.get(gname) or {}).get("type") or "").lower() == "selector":
            return gname
    skip_prefixes = ("🏠", "🐟", "🛑", "🎯", "📺", "🎮", "🍎", "Ⓜ️", "📢")
    for k, v in all_proxies.items():
        ks = str(k or "")
        if not ks or ks in ("GLOBAL", EXIT_GROUP, "DIRECT", "REJECT") or ks.startswith(skip_prefixes):
            continue
        if isinstance(v, dict) and str(v.get("type") or "").lower() == "selector":
            return ks
    return ""


def get_live_exit_group_state() -> dict[str, Any]:
    """实时读取运行中 Clash 内核里 🏠住宅出口 与机场主选择组的真实内存状态及当前分流模式。"""
    out: dict[str, Any] = {"exit_now": "", "exit_all": [], "main_group": "", "main_now": "", "routing_mode": _read_saved_routing_mode()}
    try:
        all_p = _get_all_live_proxies()
        if EXIT_GROUP in all_p and isinstance(all_p[EXIT_GROUP], dict):
            ej = all_p[EXIT_GROUP]
            out["exit_now"] = str(ej.get("now") or "")
            out["exit_all"] = [str(x) for x in (ej.get("all") or [])]
        else:
            q = urllib.parse.quote(EXIT_GROUP, safe="")
            code, body = _pipe_request("GET", f"/proxies/{q}")
            if code == 200 and body.strip().startswith("{"):
                j = json.loads(body)
                out["exit_now"] = j.get("now") or ""
                out["exit_all"] = j.get("all") or []

        mgrp = detect_live_main_group(all_p, out["exit_all"])
        if mgrp and isinstance(all_p.get(mgrp), dict):
            out["main_group"] = mgrp
            out["main_now"] = str(all_p[mgrp].get("now") or "")
        else:
            for gname in PREFERRED_MAIN_GROUPS:
                qg = urllib.parse.quote(gname, safe="")
                cg, bg = _pipe_request("GET", f"/proxies/{qg}")
                if cg == 200 and bg.strip().startswith("{"):
                    jg = json.loads(bg)
                    out["main_group"] = gname
                    out["main_now"] = jg.get("now") or ""
                    break
    except Exception:
        pass
    return out


def _get_clash_mixed_port() -> int:
    for p, key in ((CLASH_VERGE_YAML_PATH, "mixed-port"), (CLASH_DIR / "verge.yaml", "verge_mixed_port")):
        if p.exists():
            try:
                doc = yaml.safe_load(p.read_text(encoding="utf-8", errors="replace")) or {}
                pt = int(doc.get(key) or 0)
                if 1 <= pt <= 65535:
                    return pt
            except Exception:
                pass
    return 7897


def _get_all_live_proxies() -> dict[str, Any]:
    try:
        code, body = _pipe_request("GET", "/proxies")
        if code == 200 and body.strip().startswith("{"):
            return (json.loads(body).get("proxies") or {})
    except Exception:
        pass
    return {}


def _resolve_effective_leaf(start_name: str, all_proxies: dict[str, Any]) -> str:
    cur = start_name
    visited: set[str] = set()
    while cur and cur not in visited and cur in all_proxies:
        visited.add(cur)
        nxt = str((all_proxies[cur] or {}).get("now") or "")
        if not nxt:
            break
        cur = nxt
    return cur


def _find_selector_chain_for_leaf(main_grp: str, target_leaf: str, all_proxies: dict[str, Any]) -> list[tuple[str, str]]:
    """在任意嵌套层级的 Selector 分组树中寻找从 main_grp 到 target_leaf 的可手动切换路径（自底向上返回 [(group, option), ...]）。"""
    grp_obj = all_proxies.get(main_grp) or {}
    top_options = [str(x) for x in (grp_obj.get("all") or [])]
    if target_leaf in top_options:
        return [(main_grp, target_leaf)]

    # BFS 搜索仅经过 Selector 类型分组的可控切换路径（跳过不可 PUT 的 URLTest/Fallback 自动组）
    queue: list[tuple[str, list[tuple[str, str]]]] = [(main_grp, [])]
    visited: set[str] = {main_grp}
    while queue:
        cur_grp, chain_top_down = queue.pop(0)
        if len(chain_top_down) >= 3:
            continue
        c_obj = all_proxies.get(cur_grp) or {}
        for opt in [str(x) for x in (c_obj.get("all") or [])]:
            if opt == target_leaf:
                full = chain_top_down + [(cur_grp, opt)]
                return list(reversed(full))
            sub = all_proxies.get(opt)
            if isinstance(sub, dict) and str(sub.get("type") or "").lower() == "selector" and opt not in visited:
                visited.add(opt)
                queue.append((opt, chain_top_down + [(cur_grp, opt)]))

    # 兜底：若目标叶子只存在于某个 URLTest/Fallback 子组下，则直接让 main_grp 选中该顶层子组
    for opt in top_options:
        sub = all_proxies.get(opt) or {}
        sub_all = [str(x) for x in (sub.get("all") or [])]
        if target_leaf in sub_all:
            return [(main_grp, opt)]
    return []


def _find_top_option_for_leaf(main_grp: str, target_leaf: str, all_proxies: dict[str, Any]) -> str:
    chain = _find_selector_chain_for_leaf(main_grp, target_leaf, all_proxies)
    for grp, opt in chain:
        if grp == main_grp:
            return opt
    return ""


def switch_live_exit(target_name: str) -> dict[str, Any]:
    """0.1 秒直接在运行中 Clash 内核切换 🏠住宅出口 选中项，并同步写入 profiles.yaml。"""
    _ensure_rule_mode_live()
    q = urllib.parse.quote(EXIT_GROUP, safe="")
    payload = json.dumps({"name": target_name}, ensure_ascii=False).encode("utf-8")
    code, body = _pipe_request("PUT", f"/proxies/{q}", payload)
    if code not in (200, 204):
        raise RuntimeError(f"切换出口失败 (HTTP {code}): {body[:160]}")

    # 断开旧连接使浏览器刷新立即走新出口（不影响反重力）
    _pipe_request("DELETE", "/connections")

    # 同步写入全部远程订阅的 selected，防止切换订阅或打开 Clash Verge 界面时回退或误踩坏跳板
    _sync_profiles_selected({EXIT_GROUP: target_name}, sync_exit_across_all=True)
    live = get_live_exit_group_state()
    return {"switched_to": live.get("exit_now") or target_name, "live": live}


def _sync_profiles_selected(updates: dict[str, str], sync_exit_across_all: bool = False) -> None:
    if not PROFILES_YAML_PATH.exists():
        return
    try:
        prof = yaml.safe_load(PROFILES_YAML_PATH.read_text(encoding="utf-8")) or {}
        cur_uid = prof.get("current")
        exit_val = updates.get(EXIT_GROUP)

        for item in prof.get("items") or []:
            if not isinstance(item, dict) or item.get("type") != "remote":
                continue
            is_cur = (item.get("uid") == cur_uid)
            if not is_cur and not sync_exit_across_all:
                continue

            sel = item.setdefault("selected", [])
            # 读取该订阅原始组定义，校验并修复非法记忆项（防越界叶子名）
            valid_group_options: dict[str, list[str]] = {}
            all_node_names: list[str] = []
            pfile = CLASH_DIR / "profiles" / str(item.get("file") or "")
            if pfile.exists():
                try:
                    pdoc = yaml.safe_load(pfile.read_text(encoding="utf-8", errors="replace")) or {}
                    all_node_names = [str(p.get("name")) for p in (pdoc.get("proxies") or []) if isinstance(p, dict) and p.get("name")]
                    for g in pdoc.get("proxy-groups") or []:
                        if isinstance(g, dict) and g.get("name"):
                            valid_group_options[str(g["name"])] = [str(x) for x in (g.get("proxies") or [])]
                    if all_node_names and "GLOBAL" not in valid_group_options:
                        valid_group_options["GLOBAL"] = list(valid_group_options.keys()) + all_node_names
                except Exception:
                    pass

            item_updates = dict(updates) if is_cur else ({EXIT_GROUP: exit_val} if exit_val else {})
            for gname, val in item_updates.items():
                if gname != EXIT_GROUP and gname in valid_group_options and val not in valid_group_options[gname]:
                    continue
                hit = next((s for s in sel if isinstance(s, dict) and s.get("name") == gname), None)
                if hit is not None:
                    hit["now"] = val
                else:
                    sel.append({"name": gname, "now": val})

            # 清理该订阅中任何越界的非组内成员
            for s in sel:
                if not isinstance(s, dict):
                    continue
                gn = str(s.get("name") or "")
                nw = str(s.get("now") or "")
                opts = valid_group_options.get(gn)
                if not opts:
                    continue
                if nw and nw not in opts:
                    # 若曾被写入底层叶子名，自动归位到包含它的合法顶层子组或首项
                    fixed_opt = opts[0]
                    if pfile.exists():
                        try:
                            pdoc2 = yaml.safe_load(pfile.read_text(encoding="utf-8", errors="replace")) or {}
                            for subg in pdoc2.get("proxy-groups") or []:
                                if isinstance(subg, dict) and subg.get("name") in opts and nw in [str(x) for x in (subg.get("proxies") or [])]:
                                    fixed_opt = str(subg["name"])
                                    break
                        except Exception:
                            pass
                    s["now"] = fixed_opt

        PROFILES_YAML_PATH.write_text(yaml.safe_dump(prof, allow_unicode=True, sort_keys=False), encoding="utf-8")
    except Exception:
        pass


def read_current_config() -> dict[str, Any]:
    ensure_data_dir()
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        STATE_FILE.unlink(missing_ok=True)
        ensure_data_dir()
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))

    try:
        history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        if not isinstance(history, list):
            history = []
    except Exception:
        history = []

    state.setdefault("dns_profile", DEFAULT_DNS_PROFILE)
    if state["dns_profile"] not in DNS_PROFILES:
        state["dns_profile"] = DEFAULT_DNS_PROFILE

    return {
        "state": state,
        "history": history,
        "live_group": get_live_exit_group_state(),
        "dns_profiles": list_dns_profiles_public(),
    }


TRANSIT_HOSTING_KEYWORDS = (
    "as3356", "level 3", "level3", "lumen",
    "as174", "cogent",
    "as3257", "gtt ",
    "as2914", "ntt america", "ntt global",
    "as1239", "sprint",
    "as6939", "hurricane electric",
    "as1299", "arelion", "telia",
    "as6461", "zayo",
    "as9009", "m247",
    "as212238", "datacamp", "cdn77",
    "choopa", "vultr", "digitalocean", "hetzner", "ovh",
    "linode", "leaseweb", "contabo", "psychz", "zenlayer",
)


def evaluate_ip_quality(
    ip_api: dict[str, Any],
    proxycheck: dict[str, Any],
    scamalytics: dict[str, Any],
    rdap: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """确定性纯函数：判定住宅 IP 是否为真原生家宽，识别骨干网/机房托管与跨洲广播段。"""
    reasons_fail: list[str] = []
    warnings: list[str] = []
    rdap = rdap or {}

    c1 = str(ip_api.get("country") or "").strip()
    c2 = str(proxycheck.get("country") or "").strip()
    if c1 and c2 and c1.lower() != c2.lower():
        reasons_fail.append(f"跨库国家漂移（ip-api={c1} vs proxycheck={c2}），易触发异地风控")

    if ip_api.get("proxy") is True:
        reasons_fail.append("ip-api 标记 proxy=true（已入代理黑名单）")
    if ip_api.get("hosting") is True:
        reasons_fail.append("ip-api 标记 hosting=true（机房/托管段）")

    if str(proxycheck.get("proxy") or "").lower() == "yes":
        reasons_fail.append("proxycheck 标记 proxy=yes")
    risk_val = proxycheck.get("risk")
    if isinstance(risk_val, (int, float)) and risk_val >= 33:
        reasons_fail.append(f"proxycheck 风险分过高 ({risk_val})")

    if str(scamalytics.get("vpn") or "").lower() == "yes":
        reasons_fail.append("Scamalytics 标记 Anonymizing VPN=Yes")
    if str(scamalytics.get("public_proxy") or "").lower() == "yes":
        reasons_fail.append("Scamalytics 标记 Public Proxy=Yes")

    score_str = str(scamalytics.get("score") or "")
    if score_str.isdigit() and int(score_str) >= 20:
        reasons_fail.append(f"Scamalytics 欺诈分偏高 ({score_str} >= 20)")

    org_text = f"{ip_api.get('isp', '')} {ip_api.get('org', '')} {proxycheck.get('organisation', '')}"
    if "Web2Objects" in org_text:
        reasons_fail.append("命中 Web2Objects / GTT 高污染租用段")

    as_text = str(ip_api.get("as") or ip_api.get("isp") or "").strip()
    as_lower = f"{as_text} {ip_api.get('isp', '')}".lower()
    is_transit_hosting = any(k in as_lower for k in TRANSIT_HOSTING_KEYWORDS)
    if is_transit_hosting:
        warnings.append(f"骨干网/商宽托管段（{as_text or 'Transit ASN'}），非本土家庭宽带，严格检测站会判定为机房 IP")

    geo_cc = str(ip_api.get("countryCode") or "").strip().upper()
    rdap_cc = str(rdap.get("country") or "").strip().upper()
    port43 = str(rdap.get("port43") or "").strip().lower()
    is_broadcast = False
    if len(geo_cc) == 2 and len(rdap_cc) == 2 and geo_cc != rdap_cc:
        is_broadcast = True
        warnings.append(f"广播 IP（WHOIS 注册国 {rdap_cc} ≠ 落地国 {geo_cc}），非本土原生段")
    elif geo_cc in {"JP", "KR", "SG", "HK", "TW", "AU"} and port43 and "apnic" not in port43:
        is_broadcast = True
        warnings.append(f"跨洲广播 IP（注册局 {port43} ≠ 亚太 APNIC），非本土原生段")

    country_final = c1 or c2 or "Unknown"
    if country_final in EU_COUNTRIES:
        warnings.append(f"归属欧盟 ({country_final})，受 GDPR/EU AI 法案影响，部分新功能可能延后开放")

    if not c1 and not c2:
        warnings.append("外部情报库查询超时，请结合网页测速复核")

    verdict = "FAIL" if reasons_fail else ("WARN" if warnings else "PASS")
    summary = (
        "；".join(reasons_fail)
        if reasons_fail
        else ("；".join(warnings) if warnings else f"{country_final} 真·原生家庭宽带段，无代理/机房/广播脏标")
    )
    return {
        "verdict": verdict,
        "is_native_isp": not reasons_fail and not is_transit_hosting and not is_broadcast,
        "reasons_fail": reasons_fail,
        "warnings": warnings,
        "country": country_final,
        "city": str(ip_api.get("city") or proxycheck.get("city") or ""),
        "isp": str(ip_api.get("as") or ip_api.get("isp") or proxycheck.get("provider") or ""),
        "score": score_str or "N/A",
        "summary": summary,
    }


def _curl_get(url: str, timeout: int = 6) -> str:
    mp = _get_clash_mixed_port()
    for p_args in (["-x", f"http://127.0.0.1:{mp}"], []):
        r = subprocess.run(
            ["curl.exe", "-s", "-L", "--max-time", str(timeout), *p_args,
             "-A", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", url],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout
    return ""


def _pick_free_port(start: int = 18300) -> int:
    for pt in range(start, start + 100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", pt))
                return pt
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


RELAY_INFO_NOISE_RE = re.compile(
    r"(住宅|到期|过期|剩余|官网|网址|失联|故障|重置|套餐|群组|频道|倍率\s*[3-9]|Expire|Traffic|Reset|Website)",
    re.I,
)


def extract_profile_nodes(doc: dict[str, Any], base_dir: Path | None = None) -> list[dict[str, Any]]:
    """通用提取任意机场订阅的全部真实代理节点（同时兼容内联 proxies 与新一代机场 proxy-providers 缓存文件）。"""
    bdir = base_dir or CLASH_DIR
    seen_in_doc: set[str] = set()
    nodes: list[dict[str, Any]] = []

    def _ingest_list(items: Any) -> None:
        if not isinstance(items, list):
            return
        for p in items:
            if not isinstance(p, dict):
                continue
            nm = str(p.get("name") or "").strip()
            if not nm or nm in seen_in_doc or RELAY_INFO_NOISE_RE.search(nm):
                continue
            if not p.get("server") or not p.get("port"):
                continue
            seen_in_doc.add(nm)
            nodes.append(p)

    _ingest_list(doc.get("proxies"))
    providers = doc.get("proxy-providers")
    if isinstance(providers, dict):
        for prov in providers.values():
            if not isinstance(prov, dict):
                continue
            rel_path = str(prov.get("path") or "").strip()
            if not rel_path:
                continue
            cand = (bdir / rel_path).resolve()
            if not cand.exists():
                cand = (bdir / "proxies" / Path(rel_path).name).resolve()
            if cand.exists() and cand.is_file():
                try:
                    pdoc = yaml.safe_load(cand.read_text(encoding="utf-8", errors="replace")) or {}
                    if isinstance(pdoc, dict):
                        _ingest_list(pdoc.get("proxies"))
                except Exception:
                    pass
    return nodes


def _collect_candidate_relays() -> list[dict[str, Any]]:
    """无硬编码动态提取当前激活订阅的真实代理节点（优先包含用户当前实际生效叶子节点，兼容任意新机场与嵌套子组）。"""
    prof_dir = CLASH_DIR / "profiles"
    if not prof_dir.exists():
        return []

    live_grp = get_live_exit_group_state()
    all_live = _get_all_live_proxies()
    cur_effective_leaf = _resolve_effective_leaf(live_grp.get("main_now") or "", all_live)

    preferred_region_hints = ("香港", "日本", "新加坡", "洛杉矶", "台湾", "美国", "HK", "JP", "SG", "US")
    seen: set[str] = set()
    out: list[dict[str, Any]] = []

    files: list[Path] = []
    try:
        files.append(_get_active_profile_yaml())
    except Exception:
        pass
    for yf in sorted(prof_dir.glob("*.yaml"), key=lambda p: p.stat().st_size, reverse=True):
        if yf.stat().st_size >= 1000 and yf not in files:
            files.append(yf)

    for yfile in files:
        try:
            doc = yaml.safe_load(yfile.read_text(encoding="utf-8", errors="replace")) or {}
            is_active = bool(files and yfile == files[0])
            raw_nodes = [p for p in extract_profile_nodes(doc, CLASH_DIR) if str(p.get("name") or "").strip() not in seen]

            # 排序：1) 用户当前正在用的实际叶子节点必排第 1；2) 亚太/美西常用高速地区优先
            def _rank(p_obj: dict[str, Any]) -> tuple[int, int]:
                nm = str(p_obj.get("name") or "")
                is_cur_leaf = 0 if (cur_effective_leaf and nm == cur_effective_leaf) else 1
                reg_score = next((i for i, k in enumerate(preferred_region_hints) if k in nm), 99)
                return (is_cur_leaf, reg_score)

            raw_nodes.sort(key=_rank)
            cap_for_file = 8 if is_active else max(0, 10 - len(out))
            for p in raw_nodes[:cap_for_file]:
                nm = str(p["name"]).strip()
                seen.add(nm)
                p_copy = dict(p)
                p_copy["_in_active_profile"] = is_active
                out.append(p_copy)
            if len(out) >= 10:
                break
        except Exception:
            continue
    return out[:10]


def probe_relays_with_mihomo(server: str, port: int, username: str, password: str) -> list[dict[str, Any]]:
    if not MIHOMO_EXE.exists():
        return []
    relays = _collect_candidate_relays()
    if not relays:
        return []

    ctrl_port = _pick_free_port(19300)
    lport_base = _pick_free_port(18400)
    in_active_map = {r["name"]: bool(r.pop("_in_active_profile", False)) for r in relays}

    proxies = list(relays)
    listeners = []
    meta: list[tuple[str, str, str, int]] = []

    idx = 0
    for r in relays:
        rname = r["name"]
        for proto in ("socks5", "http"):
            cname = f"PROBE_{idx}"
            lp = lport_base + idx
            p_entry: dict[str, Any] = {
                "name": cname,
                "type": proto,
                "server": server,
                "port": int(port),
                "dialer-proxy": rname,
            }
            if username:
                p_entry["username"] = username
                p_entry["password"] = password
            proxies.append(p_entry)
            listeners.append({"name": f"L_{idx}", "type": "http", "port": lp, "listen": "127.0.0.1", "proxy": cname})
            meta.append((cname, rname, proto, lp))
            idx += 1

    cfg = {
        "mode": "rule",
        "external-controller": f"127.0.0.1:{ctrl_port}",
        "secret": "",
        "unified-delay": True,
        "log-level": "silent",
        "dns": {
            "enable": True,
            "ipv6": False,
            "nameserver": ["https://223.5.5.5/dns-query", "https://1.12.12.12/dns-query"],
            "proxy-server-nameserver": ["https://223.5.5.5/dns-query", "https://1.12.12.12/dns-query"],
        },
        "proxies": proxies,
        "listeners": listeners,
        "rules": ["MATCH,DIRECT"],
    }
    tdir = Path(tempfile.mkdtemp(prefix="homeport_probe_"))
    cpath = tdir / "config.yaml"
    cpath.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")

    no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    proc = subprocess.Popen(
        [str(MIHOMO_EXE), "-d", str(tdir), "-f", str(cpath)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW,
    )
    for _ in range(25):
        if proc.poll() is not None:
            break
        try:
            with no_proxy_opener.open(f"http://127.0.0.1:{ctrl_port}/version", timeout=0.5) as r_ver:
                if r_ver.status == 200:
                    break
        except Exception:
            time.sleep(0.12)

    def _test_one(item: tuple[str, str, str, int]) -> dict[str, Any]:
        cname, rname, proto, lp = item
        rr = subprocess.run(
            ["curl.exe", "-s", "--max-time", "5", "-x", f"http://127.0.0.1:{lp}", "https://api4.ipify.org"],
            capture_output=True, text=True, creationflags=CREATE_NO_WINDOW,
        )
        exit_ip = rr.stdout.strip()
        if rr.returncode != 0 or not exit_ip:
            return {
                "relay": rname, "protocol": proto, "ok": False,
                "delay_ms": 9999, "exit_ip": "", "in_active": in_active_map.get(rname, False),
            }
        q = urllib.parse.quote(cname, safe="")
        delay_ms = 800
        try:
            with no_proxy_opener.open(
                f"http://127.0.0.1:{ctrl_port}/proxies/{q}/delay?timeout=4000&url=https://www.gstatic.com/generate_204",
                timeout=4.5,
            ) as resp:
                dj = json.loads(resp.read().decode())
                delay_ms = int(dj.get("delay") or 800)
        except Exception:
            pass
        return {
            "relay": rname, "protocol": proto, "ok": True,
            "delay_ms": delay_ms, "exit_ip": exit_ip, "in_active": in_active_map.get(rname, False),
        }

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(12, len(meta))) as ex:
            results = list(ex.map(_test_one, meta))
        results.sort(key=lambda x: (0 if x["ok"] else 1, 0 if x["in_active"] else 1, x["delay_ms"]))
        return results
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except Exception:
            proc.kill()
        shutil.rmtree(tdir, ignore_errors=True)


def audit_ip(server: str, port: int, username: str = "", password: str = "") -> dict[str, Any]:
    t0 = time.time()
    server = server.strip()
    port = int(port)
    if not server or port <= 0:
        raise ValueError("请先填写有效的 IP 地址和端口")

    def _rdns() -> str:
        try:
            return socket.gethostbyaddr(server)[0]
        except Exception:
            return "NONE"

    def _ip_api() -> dict[str, Any]:
        raw = _curl_get(f"http://ip-api.com/json/{server}?fields=status,country,countryCode,regionName,city,isp,org,as,mobile,proxy,hosting")
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def _rdap() -> dict[str, Any]:
        raw = _curl_get(f"https://rdap.org/ip/{server}", timeout=5)
        try:
            return json.loads(raw) if raw.strip().startswith("{") else {}
        except Exception:
            return {}

    def _proxycheck() -> dict[str, Any]:
        raw = _curl_get(f"https://proxycheck.io/v2/{server}?vpn=1&asn=1&risk=1")
        try:
            return json.loads(raw).get(server) or {}
        except Exception:
            return {}

    def _scamalytics() -> dict[str, Any]:
        raw = _curl_get(f"https://scamalytics.com/ip/{server}")
        m_score = re.search(r"Fraud Score:\s*(\d+)", raw)
        m_risk = re.search(r'class="panel_title[^"]*"[^>]*>([^<]+)', raw)
        m_server = re.search(r"Server</th>\s*<td[^>]*>.*?>(Yes|No)<", raw, re.S)
        m_vpn = re.search(r"Anonymizing VPN</th>\s*<td[^>]*>.*?>(Yes|No)<", raw, re.S)
        m_pub = re.search(r"Public Proxy</th>\s*<td[^>]*>.*?>(Yes|No)<", raw, re.S)
        return {
            "score": m_score.group(1) if m_score else "N/A",
            "risk": m_risk.group(1).strip() if m_risk else "N/A",
            "server": m_server.group(1) if m_server else "N/A",
            "vpn": m_vpn.group(1) if m_vpn else "N/A",
            "public_proxy": m_pub.group(1) if m_pub else "N/A",
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        f_ptr = ex.submit(_rdns)
        f_api = ex.submit(_ip_api)
        f_rdap = ex.submit(_rdap)
        f_pc = ex.submit(_proxycheck)
        f_scam = ex.submit(_scamalytics)
        f_rel = ex.submit(probe_relays_with_mihomo, server, port, username, password)

        ptr = f_ptr.result()
        ip_api = f_api.result()
        rdap = f_rdap.result()
        pc = f_pc.result()
        scam = f_scam.result()
        relays = f_rel.result()

    eval_res = evaluate_ip_quality(ip_api, pc, scam, rdap)
    working_relays = [r for r in relays if r["ok"]]
    best_proto = working_relays[0]["protocol"] if working_relays else "socks5"

    return {
        "server": server,
        "port": port,
        "rdns": ptr,
        "ip_api": ip_api,
        "rdap": {"country": rdap.get("country"), "port43": rdap.get("port43"), "name": rdap.get("name")},
        "proxycheck": pc,
        "scamalytics": scam,
        "evaluation": eval_res,
        "relays": relays,
        "working_count": len(working_relays),
        "recommended_protocol": best_proto,
        "elapsed_sec": round(time.time() - t0, 2),
    }


def normalize_active_slots(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    active: list[dict[str, Any]] = []
    for idx, sl in enumerate(slots or [], start=1):
        if not sl.get("enabled", idx == 1):
            continue
        srv = str(sl.get("server") or "").strip()
        prt = int(sl.get("port") or 0)
        if not srv or prt <= 0:
            continue
        lbl = str(sl.get("label") or f"出口{idx}").strip()
        proto = "socks5" if str(sl.get("type", "socks5")).lower().startswith("socks") else "http"
        node_name = f"🏠{lbl} ({srv})"
        active.append({
            "slot_index": idx,
            "label": lbl,
            "node_name": node_name,
            "server": srv,
            "port": prt,
            "username": str(sl.get("username") or "").strip(),
            "password": str(sl.get("password") or "").strip(),
            "type": proto,
        })
    if not active:
        raise ValueError("至少需要启用并填写 1 个有效的住宅出口槽位（IP + 端口）")
    return active


def normalize_custom_domains(raw_domains: list[str] | str | None) -> list[str]:
    """将用户输入的网址或域名（支持完整 URL / 一行一个 / 逗号空格分隔）清洗为标准纯域名列表。"""
    if not raw_domains:
        return []
    items = raw_domains.splitlines() if isinstance(raw_domains, str) else list(raw_domains)
    out: list[str] = []
    seen: set[str] = set()
    for line in items:
        for tok in re.split(r"[\s,;，；]+", str(line or "").strip()):
            s = tok.strip().lower()
            if not s or s.startswith("#"):
                continue
            s = re.sub(r"^[a-z0-9+.-]+://", "", s)
            s = s.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].split(":", 1)[0].strip(".")
            if s.startswith("www.") and s.count(".") >= 2:
                s = s[4:]
            if s and "." in s and re.match(r"^[a-z0-9.-]+$", s) and s not in seen:
                seen.add(s)
                out.append(s)
    return out


def build_rules_list(
    presets: dict[str, bool],
    exempt_antigravity: bool,
    target_group: str = EXIT_GROUP,
    flclash_style: bool = False,
    custom_domains: list[str] | str | None = None,
) -> list[str]:
    rules: list[str] = []
    for cd in normalize_custom_domains(custom_domains):
        rules.append(f"DOMAIN-SUFFIX,{cd},{target_group}")
    if exempt_antigravity:
        rules.extend([
            "DOMAIN,daily-cloudcode-pa.googleapis.com,${mainAirportGroup}",
            "DOMAIN,autopush-cloudcode-pa.googleapis.com,${mainAirportGroup}",
            "DOMAIN,cloudcode-pa.googleapis.com,${mainAirportGroup}",
            "DOMAIN,oauth2.googleapis.com,${mainAirportGroup}",
        ])
    elif not presets.get("google", True) and not flclash_style:
        # 即使临时取消勾选 Google 全家桶（如切台湾/香港节点避开谷歌扫码认证），
        # 只要未勾选「Antigravity 豁免」，仍将反重力专属后端锁在住宅出口，防香港节点地区封锁导致断连
        rules.extend([
            f"DOMAIN,daily-cloudcode-pa.googleapis.com,{target_group}",
            f"DOMAIN,autopush-cloudcode-pa.googleapis.com,{target_group}",
            f"DOMAIN,cloudcode-pa.googleapis.com,{target_group}",
        ])
    if presets.get("claude", True):
        rules.extend([
            "IP-CIDR6,2607:6bc0::/48,REJECT,no-resolve",
            "IP-CIDR6,2607:6bc0:11::/48,REJECT,no-resolve",
            f"DOMAIN-SUFFIX,claude.ai,{target_group}",
            f"DOMAIN-SUFFIX,claude.com,{target_group}",
            f"DOMAIN-SUFFIX,clau.de,{target_group}",
            f"DOMAIN-SUFFIX,anthropic.com,{target_group}",
            f"DOMAIN-SUFFIX,claudeusercontent.com,{target_group}",
            f"DOMAIN-SUFFIX,claudemcpcontent.com,{target_group}",
            f"DOMAIN-SUFFIX,modelcontextprotocol.io,{target_group}",
            f"DOMAIN-KEYWORD,anthropic,{target_group}",
            f"DOMAIN-KEYWORD,claude,{target_group}",
            f"IP-CIDR,160.79.104.0/21,{target_group},no-resolve",
        ])
        if not flclash_style:
            rules.append(f"IP-ASN,399358,{target_group},no-resolve")
        if flclash_style:
            rules.append(f"PROCESS-NAME,com.anthropic.claude,{target_group}")
    if presets.get("openai", True):
        rules.extend([
            f"DOMAIN-SUFFIX,openai.com,{target_group}",
            f"DOMAIN-SUFFIX,chatgpt.com,{target_group}",
            f"DOMAIN-SUFFIX,oaistatic.com,{target_group}",
            f"DOMAIN-SUFFIX,oaiusercontent.com,{target_group}",
            f"DOMAIN-SUFFIX,sora.com,{target_group}",
        ])
        if flclash_style:
            rules.append(f"PROCESS-NAME,com.openai.chatgpt,{target_group}")
    if presets.get("google", True):
        rules.extend([
            f"DOMAIN-SUFFIX,google.com,{target_group}",
            f"DOMAIN-SUFFIX,google.com.hk,{target_group}",
            f"DOMAIN-SUFFIX,google.co.jp,{target_group}",
            f"DOMAIN-SUFFIX,google.com.tw,{target_group}",
            f"DOMAIN-SUFFIX,google.com.sg,{target_group}",
            f"DOMAIN-SUFFIX,googleapis.com,{target_group}",
            f"DOMAIN-SUFFIX,gstatic.com,{target_group}",
            f"DOMAIN-SUFFIX,googleusercontent.com,{target_group}",
            f"DOMAIN-SUFFIX,gmail.com,{target_group}",
            f"DOMAIN-SUFFIX,google.dev,{target_group}",
            f"DOMAIN-SUFFIX,withgoogle.com,{target_group}",
            f"DOMAIN-SUFFIX,deepmind.com,{target_group}",
            f"DOMAIN-SUFFIX,deepmind.google,{target_group}",
            f"DOMAIN-SUFFIX,g.co,{target_group}",
            f"DOMAIN-SUFFIX,pki.goog,{target_group}",
            f"DOMAIN,accounts.youtube.com,{target_group}",
            f"DOMAIN-SUFFIX,recaptcha.net,{target_group}",
        ])
        if flclash_style:
            rules.extend([
                f"PROCESS-NAME,com.android.vending,{target_group}",
                f"PROCESS-NAME,com.google.android.apps.walletnfcrel,{target_group}",
            ])
    if presets.get("twitter", True):
        rules.extend([
            f"DOMAIN-SUFFIX,x.com,{target_group}",
            f"DOMAIN-SUFFIX,twitter.com,{target_group}",
            f"DOMAIN-SUFFIX,t.co,{target_group}",
            f"DOMAIN-SUFFIX,twimg.com,{target_group}",
            f"DOMAIN-SUFFIX,twtrdns.net,{target_group}",
            f"DOMAIN-SUFFIX,ads-twitter.com,{target_group}",
            f"DOMAIN-SUFFIX,periscope.tv,{target_group}",
            f"DOMAIN-SUFFIX,pscp.tv,{target_group}",
            f"DOMAIN-SUFFIX,vine.co,{target_group}",
            f"DOMAIN-SUFFIX,x.ai,{target_group}",
            f"DOMAIN-SUFFIX,grok.com,{target_group}",
            f"DOMAIN-SUFFIX,xpayments.com,{target_group}",
            # X Money 实况抓获的反 VPN / 分流探针与合作银行 KYC 域名（防双 IP 分裂被拒）
            f"DOMAIN-SUFFIX,sardine.ai,{target_group}",
            f"DOMAIN-SUFFIX,plaid.com,{target_group}",
            f"DOMAIN-SUFFIX,socure.com,{target_group}",
            f"DOMAIN-SUFFIX,sentilink.com,{target_group}",
            f"DOMAIN-SUFFIX,alloy.com,{target_group}",
            f"DOMAIN-SUFFIX,prove.com,{target_group}",
            f"DOMAIN-SUFFIX,crossriver.com,{target_group}",
            f"DOMAIN-SUFFIX,depositorcontrol.com,{target_group}",
            f"DOMAIN-SUFFIX,arkoselabs.com,{target_group}",
            f"DOMAIN-SUFFIX,funcaptcha.com,{target_group}",
        ])
        if flclash_style:
            rules.extend([
                f"PROCESS-NAME,com.twitter.android,{target_group}",
                f"PROCESS-NAME,ai.x.grok,{target_group}",
            ])
    if presets.get("stripe", True):
        rules.extend([
            f"DOMAIN-SUFFIX,stripe.com,{target_group}",
            f"DOMAIN-SUFFIX,stripe.network,{target_group}",
            f"DOMAIN-SUFFIX,stripecdn.com,{target_group}",
            f"DOMAIN-SUFFIX,withpersona.com,{target_group}",
            f"DOMAIN-SUFFIX,persona.com,{target_group}",
            f"DOMAIN-SUFFIX,sardine.ai,{target_group}",
            f"DOMAIN-SUFFIX,fpjs.io,{target_group}",
            f"DOMAIN-SUFFIX,fpnpmcdn.net,{target_group}",
            f"DOMAIN-SUFFIX,fingerprint.com,{target_group}",
            f"DOMAIN-SUFFIX,online-metrix.net,{target_group}",
            f"DOMAIN-SUFFIX,castle.io,{target_group}",
            f"DOMAIN-SUFFIX,sift.com,{target_group}",
            f"DOMAIN-SUFFIX,siftscience.com,{target_group}",
            f"DOMAIN-SUFFIX,hcaptcha.com,{target_group}",
            f"DOMAIN-SUFFIX,challenges.cloudflare.com,{target_group}",
            f"DOMAIN-SUFFIX,sentry.io,{target_group}",
            f"DOMAIN-KEYWORD,browser-intake,{target_group}",
            f"DOMAIN-SUFFIX,datadoghq.com,{target_group}",
            f"DOMAIN-SUFFIX,growthbook.io,{target_group}",
            f"DOMAIN-SUFFIX,usefathom.com,{target_group}",
            f"DOMAIN-SUFFIX,segment.io,{target_group}",
            f"DOMAIN-SUFFIX,siftscience.com,{target_group}",
            f"DOMAIN-SUFFIX,intercom.io,{target_group}",
            f"DOMAIN-SUFFIX,intercomcdn.com,{target_group}",
        ])
    if presets.get("ipcheck", True):
        rules.extend([
            "DOMAIN,api6.ipify.org,REJECT",
            "DOMAIN,api-ipv6.ip.sb,REJECT",
            f"DOMAIN,ipv4.webshare.io,{target_group}",
            "DOMAIN-SUFFIX,webshare.io,${mainAirportGroup}",
            f"DOMAIN-SUFFIX,ipinfo.io,{target_group}",
            f"DOMAIN-SUFFIX,ipx.al,{target_group}",
            f"DOMAIN-SUFFIX,ip.sb,{target_group}",
            f"DOMAIN-SUFFIX,ipify.org,{target_group}",
            f"DOMAIN-SUFFIX,ipapi.co,{target_group}",
            f"DOMAIN-SUFFIX,ipapi.is,{target_group}",
            f"DOMAIN-SUFFIX,geojs.io,{target_group}",
            f"DOMAIN-SUFFIX,ippure.com,{target_group}",
            f"DOMAIN-SUFFIX,ping0.cc,{target_group}",
            f"DOMAIN-SUFFIX,ipfinal.com,{target_group}",
            f"DOMAIN-SUFFIX,ipqualityscore.com,{target_group}",
            f"DOMAIN-SUFFIX,ipcheck.ing,{target_group}",
            f"DOMAIN-SUFFIX,scamalytics.com,{target_group}",
            f"DOMAIN-SUFFIX,whoer.net,{target_group}",
            f"DOMAIN-SUFFIX,browserleaks.com,{target_group}",
            f"DOMAIN-SUFFIX,browserleaks.org,{target_group}",
            f"DOMAIN-SUFFIX,ipleak.net,{target_group}",
            f"DOMAIN-SUFFIX,ipleak.com,{target_group}",
            f"DOMAIN-SUFFIX,ipleak.org,{target_group}",
            f"DOMAIN-SUFFIX,dnsleaktest.com,{target_group}",
            f"DOMAIN-SUFFIX,bash.ws,{target_group}",
            f"DOMAIN-SUFFIX,surfsharkdns.com,{target_group}",
            f"DOMAIN-SUFFIX,expressapisv2.net,{target_group}",
            f"DOMAIN-SUFFIX,dnscheck.tools,{target_group}",
            f"DOMAIN-SUFFIX,addr.tools,{target_group}",
            f"DOMAIN-SUFFIX,mullvad.net,{target_group}",
            f"DOMAIN-SUFFIX,astrill.com,{target_group}",
            f"DOMAIN-SUFFIX,perfect-privacy.com,{target_group}",
        ])
    return rules


def generate_script_js(
    slots: list[dict[str, Any]],
    presets: dict[str, bool] | None = None,
    exempt_antigravity: bool = False,
    flclash_style: bool = False,
    custom_domains: list[str] | str | None = None,
    routing_mode: str = "smart",
    dns_profile: str | None = None,
) -> str:
    """生成极简双层架构脚本：不再创建多余的住宅中转组，住宅出口直接跟随机场主选择组（🔰 选择节点）。"""
    active = normalize_active_slots(slots)
    presets = presets or dict(DEFAULT_PRESETS)
    if custom_domains is None or dns_profile is None:
        _saved = read_current_config()["state"]
        if custom_domains is None:
            custom_domains = _saved.get("custom_domains") or []
        if dns_profile is None:
            dns_profile = _saved.get("dns_profile") or DEFAULT_DNS_PROFILE
    dns_key, dns_spec = resolve_dns_profile(dns_profile)
    dns_default_json = json.dumps(dns_spec["default_nameserver"], ensure_ascii=False)
    dns_domestic_json = json.dumps(dns_spec["domestic"], ensure_ascii=False)
    dns_overseas_json = json.dumps(dns_spec["overseas"], ensure_ascii=False)
    if flclash_style or routing_mode not in VALID_ROUTING_MODES:
        routing_mode = "smart"

    homes_payload = [
        {
            "name": s["node_name"],
            "type": s["type"],
            "server": s["server"],
            "port": s["port"],
            "username": s["username"],
            "password": s["password"],
        }
        for s in active
    ]

    rules = build_rules_list(presets, exempt_antigravity, EXIT_GROUP, flclash_style=flclash_style, custom_domains=custom_domains)
    rules_lines = ",\n    ".join(
        f"`{r}`" if "${mainAirportGroup}" in r else json.dumps(r, ensure_ascii=False)
        for r in rules
    )
    homes_json = json.dumps(homes_payload, ensure_ascii=False, indent=2)

    fn_head = "function main(config) {" if flclash_style else "function main(config, profileName) {"
    fn_tail = "}"
    bettbox_meta = (
        f'const Compatible_With_Bettbox = {{ policyGroupOptions: ["{EXIT_GROUP}"] }};\n'
        if flclash_style
        else ""
    )
    bettbox_banner = (
        "// 适用客户端：Android Bettbox / FlClash（Mihomo 内核 · v3.6 fake-ip + 纯IP引导DNS极速版）\n"
        "// 首次导入（Bettbox）：底部「配置」→ 右上角「>_（覆写脚本）」→ 右下角「＋ 通过文件导入」→ 右上角「⚙️（按配置指定脚本）」把你的订阅设为本脚本\n"
        "// 覆盖更新（Bettbox）：底部「配置」→ 右上角「>_（覆写脚本）」→ 点已有脚本右侧「⋮ › 编辑」全选粘贴保存（保持原绑定不掉线）\n"
        if flclash_style
        else ""
    )

    return f"""{bettbox_banner}// homeport · 住宅IP配置工作台生成（极简双层架构：🏠住宅出口切换美/日 + 跳板直接跟随主选择节点）
// 更新时间: {time.strftime("%Y-%m-%d %H:%M:%S")}
// 链路：本机 → 你在「🔰 选择节点」里选的快节点（跳板）→「🏠住宅出口」选中的美国/日本住宅 IP → 目标网站

const HOMES = {homes_json};
const EXIT_GROUP = "{EXIT_GROUP}";
const ROUTING_MODE = "{routing_mode}";
{bettbox_meta}
{fn_head}
  config.proxies = config.proxies || [];
  config["proxy-groups"] = config["proxy-groups"] || [];
  const groups = config["proxy-groups"];
  const homeNames = new Set(HOMES.map((h) => h.name));

  // 清理历史注入组，保持面板只有「🏠住宅出口」+ 机场原生的「🔰 选择节点」
  for (const name of [EXIT_GROUP, "🏠住宅出口-勿选", "🪜住宅中转", "⚡住宅中转-自动", "🪜住宅跳板"]) {{
    const idx = groups.findIndex((g) => g.name === name);
    if (idx !== -1) groups.splice(idx, 1);
  }}
  const groupNamesSet = new Set(groups.map((g) => g.name));
  let mainAirportGroup = "";
  for (const preferred of ["🔰 选择节点", "🚀 节点选择", "节点选择", "🚀 手动切换", "Proxy", "PROXY"]) {{
    if (groupNamesSet.has(preferred)) {{
      mainAirportGroup = preferred;
      break;
    }}
  }}
  if (!mainAirportGroup) {{
    for (let i = (config.rules || []).length - 1; i >= 0; i--) {{
      const parts = String(config.rules[i] || "").split(",").map((x) => x.trim());
      if (/^(MATCH|FINAL)$/i.test(parts[0]) && groupNamesSet.has(parts[1]) && !/漏网|Final/i.test(parts[1])) {{
        mainAirportGroup = parts[1];
        break;
      }}
    }}
  }}
  if (!mainAirportGroup) {{
    mainAirportGroup = (groups.find((g) => g.type === "select") || {{}}).name || "DIRECT";
  }}

  // 防止 include-all 自动组把住宅节点收进去死循环
  for (const g of groups) {{
    if (g["include-all"] || g["include-all-proxies"]) {{
      g["exclude-filter"] = g["exclude-filter"] ? g["exclude-filter"] + "|🏠|住宅出口" : "🏠|住宅出口";
    }}
  }}

  // 注入住宅落地节点，dialer-proxy 直接跟随机场主选择组（你在选择节点里点哪个快节点，中转就走哪个）
  config.proxies = config.proxies.filter((p) => p && !p.name.startsWith("🏠") && p.name !== "🏠住宅出口-勿选");
  for (const h of HOMES) {{
    const node = {{ ...h }};
    if (mainAirportGroup && mainAirportGroup !== "DIRECT") {{
      node["dialer-proxy"] = mainAirportGroup;
    }}
    if (!node.username) {{
      delete node.username;
      delete node.password;
    }}
    config.proxies.push(node);
  }}

  const exitOptions = [...HOMES.map((h) => h.name)];
  if (mainAirportGroup && !exitOptions.includes(mainAirportGroup)) {{
    exitOptions.push(mainAirportGroup);
  }}
  groups.unshift({{
    name: EXIT_GROUP,
    type: "select",
    proxies: exitOptions,
  }});

  const rules = [
    {rules_lines}
  ];

  // 根治本地国内 DNS 泄露（同时兼容 GEOIP,CN 与 RULE-SET,cn-ip 等各类上游订阅）：
  // 1) 在国内 IP 规则或兜底 MATCH 前补齐离线 GEOSITE,cn，确保 11 万+ 国内域名零 DNS 查询直连；
  // 2) 为漏写 no-resolve 的 IP-CIDR / GEOIP / IP-ASN 及 ipcidr 型 RULE-SET 自动补上 no-resolve！
  const ipRuleSets = new Set();
  const rpObj = config["rule-providers"] || {{}};
  for (const [rk, rv] of Object.entries(rpObj)) {{
    if (rv && String(rv.behavior || "").toLowerCase() === "ipcidr") {{
      ipRuleSets.add(rk);
    }}
  }}
  const hardenedBaseRules = [];
  let injectedGeositeCn = false;
  for (const rawRule of (config.rules || [])) {{
    const r = String(rawRule || "").trim();
    if (!r) continue;
    const upper = r.toUpperCase();
    if (
      !injectedGeositeCn &&
      (upper.startsWith("GEOIP,CN,") || upper.startsWith("RULE-SET,CN-IP,") || upper.startsWith("MATCH,"))
    ) {{
      const parts = r.split(",");
      const cnTarget = upper.startsWith("MATCH,") ? "DIRECT" : (parts[2] || "DIRECT");
      if ({str(not flclash_style).lower()}) {{
        hardenedBaseRules.push("GEOSITE,private,DIRECT");
        hardenedBaseRules.push(`GEOSITE,cn,${{cnTarget}}`);
      }} else {{
        hardenedBaseRules.push("DOMAIN-SUFFIX,lan,DIRECT");
        hardenedBaseRules.push("DOMAIN-SUFFIX,local,DIRECT");
        hardenedBaseRules.push(`DOMAIN-SUFFIX,cn,${{cnTarget}}`);
      }}
      injectedGeositeCn = true;
    }}
    let needsNoResolve = (
      upper.startsWith("IP-CIDR,") ||
      upper.startsWith("IP-CIDR6,") ||
      upper.startsWith("GEOIP,") ||
      upper.startsWith("IP-ASN,")
    );
    if (!needsNoResolve && upper.startsWith("RULE-SET,")) {{
      const rsName = r.split(",")[1] || "";
      if (ipRuleSets.has(rsName)) needsNoResolve = true;
    }}
    if (needsNoResolve && !r.toLowerCase().endsWith(",no-resolve")) {{
      hardenedBaseRules.push(`${{r}},no-resolve`);
    }} else {{
      hardenedBaseRules.push(r);
    }}
  }}
  // 纯 IP 引导 + 可切换 DNS 解析方案（{dns_key}）+ 安卓 TUN fake-ip 瞬时响应（零无引导域名 DoH 死锁断流）
  config.dns = Object.assign({{}}, config.dns || {{}}, {{
    enable: true,
    ipv6: false,
    {('"enhanced-mode": "fake-ip",\n    "fake-ip-range": "198.18.0.1/15",\n    "fake-ip-filter": ["*.lan", "*.local", "+.msftconnecttest.com", "+.msftncsi.com", "localhost.ptlogin2.qq.com", "+.stun.*.*", "+.stun.*.*.*"],\n    ' if flclash_style else "")}"default-nameserver": {dns_default_json},
    "respect-rules": true,
    "proxy-server-nameserver": {dns_domestic_json},
    "direct-nameserver": {dns_domestic_json},
    "nameserver-policy": {{
      {('"+.cn"' if flclash_style else '"geosite:cn,private"')}: {dns_domestic_json}
    }},
    nameserver: {dns_overseas_json}
  }});
  const privateLanRules = [
    "DOMAIN-SUFFIX,lan,DIRECT",
    "DOMAIN-SUFFIX,local,DIRECT",
    "DOMAIN,localhost,DIRECT",
    "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
    "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
    "IP-CIDR,100.64.0.0/10,DIRECT,no-resolve",
    "IP-CIDR6,::1/128,DIRECT,no-resolve",
    "IP-CIDR6,fc00::/7,DIRECT,no-resolve",
    "IP-CIDR6,fe80::/10,DIRECT,no-resolve"
  ];
  if (ROUTING_MODE === "global_residential") {{
    config.rules = privateLanRules.concat(rules, [`MATCH,${{EXIT_GROUP}}`]);
  }} else if (ROUTING_MODE === "global_proxy") {{
    config.rules = privateLanRules.concat(rules, [`MATCH,${{mainAirportGroup}}`]);
  }} else {{
    config.rules = rules.concat(hardenedBaseRules);
  }}
  return config;
{fn_tail}
"""


SHADOWROCKET_EXIT_REMARK = "🏠住宅出口-勿选"


def build_shadowrocket_module(
    presets: dict[str, bool] | None = None,
    custom_domains: list[str] | str | None = None,
) -> str:
    """生成增强版 Shadowrocket .module（过滤 Clash 专属 IP-ASN,no-resolve 语法，兼容全部小火箭版本）。"""
    presets = presets or dict(DEFAULT_PRESETS)
    raw_rules = build_rules_list(presets, exempt_antigravity=False, target_group=SHADOWROCKET_EXIT_REMARK, flclash_style=False, custom_domains=custom_domains)
    sr_rules: list[str] = []
    for r in raw_rules:
        if r.upper().startswith("IP-ASN,"):
            continue
        if "${mainAirportGroup}" in r:
            sr_rules.append(r.replace("${mainAirportGroup}", "PROXY"))
        else:
            sr_rules.append(r)
    lines = [
        "#!name=Homeport Pro (Claude+ChatGPT+Google+Stripe)",
        f"#!desc=敏感AI与支付域名统一走名为 {SHADOWROCKET_EXIT_REMARK} 的代理分组（含 ChatGPT/OpenAI 与 Webshare 后台防套娃）",
        "",
        "[Rule]",
        *sr_rules,
        "",
    ]
    return "\n".join(lines)


def build_shadowrocket_full_conf(
    presets: dict[str, bool] | None = None,
    custom_domains: list[str] | str | None = None,
) -> str:
    """将当前激活机场订阅分流规则 + 🏠住宅出口-勿选 代理分组 + 置顶住宅规则合成为一键可用的小火箭 .conf（换新机场自动适配）。"""
    presets = presets or dict(DEFAULT_PRESETS)
    raw_top = build_rules_list(presets, exempt_antigravity=False, target_group=SHADOWROCKET_EXIT_REMARK, flclash_style=False, custom_domains=custom_domains)
    top_rules: list[str] = []
    for r in raw_top:
        if r.upper().startswith("IP-ASN,"):
            continue
        top_rules.append(r.replace("${mainAirportGroup}", "🔰 选择节点"))

    src_yaml: Path | None = None
    src_label = "当前机场订阅"
    if PROFILES_YAML_PATH.exists():
        try:
            pdoc = yaml.safe_load(PROFILES_YAML_PATH.read_text(encoding="utf-8", errors="replace")) or {}
            cur_uid = str(pdoc.get("current") or "")
            cand_paths: list[tuple[int, int, int, Path, str]] = []
            for it in pdoc.get("items") or []:
                if not isinstance(it, dict):
                    continue
                fn = str(it.get("file") or "")
                uid = str(it.get("uid") or "")
                nm = str(it.get("name") or fn)
                if fn.endswith((".yaml", ".yml")):
                    cand = CLASH_DIR / "profiles" / fn
                    if cand.exists() and cand.stat().st_size >= 500:
                        inline_cnt = 0
                        try:
                            tdoc = yaml.safe_load(cand.read_text(encoding="utf-8", errors="replace")) or {}
                            inline_cnt = sum(
                                1 for rr in (tdoc.get("rules") or [])
                                if str(rr or "").strip() and not str(rr).strip().upper().startswith(("RULE-SET,", "IP-ASN,", "PROCESS-NAME,"))
                            )
                        except Exception:
                            inline_cnt = 0
                        # 小火箭不支持 Clash RULE-SET：优先选用含丰富内联分流规则(>=100条)的机场订阅作为规则底板，同级优先当前激活订阅
                        has_rich_inline = 0 if inline_cnt >= 100 else 1
                        is_cur_rank = 0 if uid == cur_uid else 1
                        cand_paths.append((has_rich_inline, is_cur_rank, -inline_cnt, cand, nm))
            if cand_paths:
                cand_paths.sort(key=lambda x: (x[0], x[1], x[2]))
                src_yaml = cand_paths[0][3]
                src_label = cand_paths[0][4]
        except Exception:
            pass
    base_rules: list[str] = []
    if src_yaml is not None and src_yaml.exists():
        doc = yaml.safe_load(src_yaml.read_text(encoding="utf-8", errors="replace")) or {}
        src_groups = {str(g.get("name") or "") for g in (doc.get("proxy-groups") or []) if isinstance(g, dict)}
        sr_builtin_groups = {
            "🔰 选择节点", "📲 电报信息", "💬 OpenAI", "📹 油管视频", "🎥 奈飞视频",
            "📺 巴哈姆特", "📺 哔哩哔哩", "🌍 国外媒体", "🌏 国内媒体", "📢 谷歌FCM",
            "Ⓜ️ 微软云盘", "Ⓜ️ 微软服务", "🍎 苹果服务", "🎮 游戏平台", "🎶 网易音乐",
            "🐟 漏网之鱼", "🎯 全球直连", "🛑 广告拦截", "🍃 应用净化", "DIRECT", "REJECT", "PROXY",
        }
        for raw in (doc.get("rules") or []):
            r = str(raw or "").strip()
            if not r:
                continue
            up = r.upper()
            if up.startswith(("RULE-SET,", "IP-ASN,", "PROCESS-NAME,")):
                continue
            parts = r.split(",")
            target_idx = 1 if up.startswith("MATCH,") else (2 if len(parts) >= 3 else -1)
            if target_idx >= 0:
                t_grp = parts[target_idx].strip()
                if t_grp in src_groups and t_grp not in sr_builtin_groups:
                    parts[target_idx] = "🔰 选择节点"
                    r = ",".join(parts)
                    up = r.upper()
            if up.startswith("MATCH,"):
                target = r.split(",", 1)[1].strip()
                base_rules.append(f"FINAL,{target}")
            elif up.startswith("DST-PORT,"):
                base_rules.append("DEST-PORT," + r.split(",", 1)[1])
            elif up.startswith(("IP-CIDR,", "IP-CIDR6,", "GEOIP,")) and not r.lower().endswith(",no-resolve"):
                base_rules.append(f"{r},no-resolve")
            else:
                base_rules.append(r)
        if len(base_rules) < 10:
            base_rules = ["DOMAIN-SUFFIX,cn,DIRECT", "GEOIP,CN,DIRECT,no-resolve", *[x for x in base_rules if x.upper().startswith("FINAL,")]]
            if not any(x.upper().startswith("FINAL,") for x in base_rules):
                base_rules.append("FINAL,🔰 选择节点")
    else:
        base_rules = ["DOMAIN-SUFFIX,cn,DIRECT", "GEOIP,CN,DIRECT,no-resolve", "FINAL,🔰 选择节点"]

    lines = [
        f"# Shadowrocket 一体化配置：基于 {src_label} 自动合成 + 🏠住宅出口-勿选（美/日双节点分组）",
        "[General]",
        "bypass-system = true",
        "skip-proxy = 192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12, localhost, *.local, captive.apple.com",
        "bypass-tun = 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.0.0.0/24, 192.168.0.0/16, 224.0.0.0/4, 255.255.255.255/32",
        "dns-server = https://223.5.5.5/dns-query, https://dns.alidns.com/dns-query, system",
        "ipv6 = false",
        "prefer-ipv6 = false",
        "",
        "[Proxy Group]",
        f"{SHADOWROCKET_EXIT_REMARK} = select, policy-regex-filter=🏠",
        "🔰 选择节点 = select, policy-regex-filter=^(?!.*(🏠|美国\\s*Z0[12]|到期|剩余|官网|套餐|重置)).*$",
        "🌏 爱奇艺&哔哩哔哩 = select, DIRECT, 🔰 选择节点, policy-regex-filter=^(?!.*🏠).*(香港|台湾|HK|TW).*$",
        "📺 动画疯 = select, 🔰 选择节点, DIRECT, policy-regex-filter=^(?!.*🏠).*(台湾|TW).*$",
        "🎮 Steam 登录/下载 = select, DIRECT, 🔰 选择节点",
        "🎮 Steam 商店/社区 = select, 🔰 选择节点, DIRECT",
        "🌩️ Cloudflare = select, 🔰 选择节点, DIRECT",
        "☁️ OneDrive = select, 🔰 选择节点, DIRECT",
        "🎓学术网站 = select, DIRECT, 🔰 选择节点",
        "🇨🇳 国内网站 = select, DIRECT, 🔰 选择节点",
        "🛑 拦截广告 = select, REJECT, DIRECT, 🔰 选择节点",
        "🐟 漏网之鱼 = select, 🔰 选择节点, DIRECT",
        "",
        "[Rule]",
        *top_rules,
        *base_rules,
        "",
    ]
    return "\n".join(lines)


def build_desktop_dns_config(dns_profile: str | None = None) -> dict[str, Any]:
    """生成桌面端纯 IP 引导 + 加密 DoH 防劫持零死锁 DNS 配置（接管态与恢复原貌态共用）。"""
    if dns_profile is None:
        try:
            dns_profile = json.loads(STATE_FILE.read_text(encoding="utf-8")).get("dns_profile")
        except Exception:
            dns_profile = DEFAULT_DNS_PROFILE
    _, spec = resolve_dns_profile(dns_profile)
    return {
        "enable": True,
        "ipv6": False,
        "default-nameserver": list(spec["default_nameserver"]),
        "respect-rules": True,
        "proxy-server-nameserver": list(spec["domestic"]),
        "direct-nameserver": list(spec["domestic"]),
        "nameserver-policy": {
            "geosite:cn,private": list(spec["domestic"]),
        },
        "nameserver": list(spec["overseas"]),
    }


def audit_bettbox_dns_and_rules(rendered: dict[str, Any]) -> list[str]:
    """确定性守门函数：校验安卓 Bettbox / FlClash 渲染后配置不存在无引导 DNS 死锁、缺 fake-ip 或离线 GeoSite/ASN 强依赖。"""
    issues: list[str] = []
    dns = rendered.get("dns") or {}
    if dns.get("enhanced-mode") != "fake-ip":
        issues.append("missing enhanced-mode: fake-ip")
    if not (dns.get("default-nameserver") or []):
        issues.append("missing default-nameserver bootstrap IPs")
    if not (dns.get("direct-nameserver") or []):
        issues.append("missing direct-nameserver for CN DIRECT rules")
    for ns in (dns.get("nameserver") or []):
        s = str(ns)
        if "dns.google" in s or "cloudflare-dns.com" in s:
            issues.append(f"bootstrap-dependent domain DoH in nameserver: {s}")
    for r in (rendered.get("rules") or []):
        ru = str(r).upper()
        if ru.startswith("IP-ASN,"):
            issues.append(f"unsupported/fragile IP-ASN rule: {r}")
        if ru.startswith("GEOSITE,"):
            issues.append(f"fragile GEOSITE rule in Bettbox script: {r}")
    for pol_k in (dns.get("nameserver-policy") or {}).keys():
        if "geosite:" in str(pol_k).lower():
            issues.append(f"fragile geosite nameserver-policy key: {pol_k}")
    return issues


def generate_client_exports(
    slots: list[dict[str, Any]],
    presets: dict[str, bool] | None = None,
    exempt_antigravity: bool = False,
    active_slot: int = 1,
    custom_domains: list[str] | str | None = None,
    dns_profile: str | None = None,
) -> dict[str, Any]:
    active = normalize_active_slots(slots)
    verge_js = generate_script_js(slots, presets, exempt_antigravity, flclash_style=False, custom_domains=custom_domains, dns_profile=dns_profile)
    flclash_js = generate_script_js(slots, presets, exempt_antigravity, flclash_style=True, custom_domains=custom_domains, dns_profile=dns_profile)
    mock_rendered = _run_node_transform(
        {
            "proxies": [{"name": "🇭🇰 香港Z02 | IEPL", "type": "ss", "server": "1.2.3.4", "port": 443, "cipher": "aes-128-gcm", "password": "x"}],
            "proxy-groups": [{"name": "🔰 选择节点", "type": "select", "proxies": ["🇭🇰 香港Z02 | IEPL"]}],
            "rules": ["GEOIP,CN,DIRECT", "MATCH,🔰 选择节点"],
        },
        flclash_js,
    )
    bettbox_issues = audit_bettbox_dns_and_rules(mock_rendered)
    if bettbox_issues:
        raise RuntimeError(f"Bettbox 导出自检未通过: {bettbox_issues}")

    primary = active[0]
    for s in active:
        if s["slot_index"] == active_slot:
            primary = s
            break

    def _make_sr_uri(s: dict[str, Any], remark_text: str) -> str:
        # Shadowrocket 标准协议：SOCKS5 必须用 socks://（严禁写 socks5://，否则小火箭剪贴板与扫码均不识别！），且保留标准 Base64 '=' 补位
        b64_cred = base64.b64encode(
            f"{s['username']}:{s['password']}@{s['server']}:{s['port']}".encode("utf-8")
        ).decode("ascii")
        sr_scheme = "socks" if s["type"] == "socks5" else "http"
        return f"{sr_scheme}://{b64_cred}?remarks={urllib.parse.quote(remark_text)}"

    # 主力槽位使用 🏠住宅出口-勿选 精准对接模块默认规则；第二槽位同时导出为 🏠日本住宅-勿选（或对应槽位名）供双节点并存切换
    sr_lines: list[str] = [_make_sr_uri(primary, SHADOWROCKET_EXIT_REMARK)]
    backup_lines: list[str] = []
    all_sr_nodes: list[dict[str, Any]] = [
        {
            "is_primary": True,
            "slot_index": primary["slot_index"],
            "title": f"主力：{primary['label']} ({primary['server']})",
            "remark": SHADOWROCKET_EXIT_REMARK,
            "uri": _make_sr_uri(primary, SHADOWROCKET_EXIT_REMARK),
            "server": primary["server"],
            "port": primary["port"],
            "username": primary["username"],
            "password": primary["password"],
            "type": "Socks5" if primary["type"] == "socks5" else "HTTP",
        }
    ]
    for s in active:
        if s is not primary:
            sec_remark = "🏠日本住宅-勿选" if "日" in s["label"] or "JP" in s["label"].upper() else f"🏠{s['label']}-勿选"
            sec_uri = _make_sr_uri(s, sec_remark)
            backup_lines.append(sec_uri)
            all_sr_nodes.append({
                "is_primary": False,
                "slot_index": s["slot_index"],
                "title": f"备用：{s['label']} ({s['server']})",
                "remark": sec_remark,
                "uri": sec_uri,
                "server": s["server"],
                "port": s["port"],
                "username": s["username"],
                "password": s["password"],
                "type": "Socks5" if s["type"] == "socks5" else "HTTP",
            })

    return {
        "clash_verge_js": verge_js,
        "flclash_js": flclash_js,
        "shadowrocket_uris": "\n".join(sr_lines),
        "shadowrocket_backup_uris": "\n".join(backup_lines),
        "shadowrocket_nodes": all_sr_nodes,
        "shadowrocket_primary_manual": all_sr_nodes[0],
        "shadowrocket_module_url": "",
        "shadowrocket_custom_module": build_shadowrocket_module(presets, custom_domains=custom_domains),
        "shadowrocket_full_conf": build_shadowrocket_full_conf(presets, custom_domains=custom_domains),
    }


def _get_active_profile_yaml() -> Path:
    prof_cfg = yaml.safe_load(PROFILES_YAML_PATH.read_text(encoding="utf-8")) or {}
    cur_uid = prof_cfg.get("current")
    for item in prof_cfg.get("items") or []:
        if item.get("uid") == cur_uid and item.get("file"):
            p = CLASH_DIR / "profiles" / str(item["file"])
            if p.exists():
                return p
    raise FileNotFoundError("未找到当前激活的 Clash Verge 订阅文件")


def _run_node_transform(raw_cfg: dict[str, Any], js_code: str) -> dict[str, Any]:
    tdir = Path(tempfile.mkdtemp(prefix="homeport_node_"))
    try:
        in_f = tdir / "in.json"
        js_f = tdir / "script.js"
        out_f = tdir / "out.json"
        runner = tdir / "run.js"
        in_f.write_text(json.dumps(raw_cfg, ensure_ascii=False), encoding="utf-8")
        js_f.write_text(js_code, encoding="utf-8")
        runner.write_text(
            "const fs = require('fs');\n"
            "const cfg = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));\n"
            "const code = fs.readFileSync(process.argv[3], 'utf8');\n"
            "const main = new Function(code + '\\nreturn main;')();\n"
            "const res = main(cfg, 'active.yaml');\n"
            "fs.writeFileSync(process.argv[4], JSON.stringify(res));\n",
            encoding="utf-8",
        )
        r = subprocess.run(
            ["node", str(runner), str(in_f), str(js_f), str(out_f)],
            capture_output=True, text=True, creationflags=CREATE_NO_WINDOW,
        )
        if r.returncode != 0:
            raise RuntimeError(f"扩展脚本 JS 执行失败: {r.stderr.strip()}")
        return json.loads(out_f.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(tdir, ignore_errors=True)


def apply_to_clash_verge(
    slots: list[dict[str, Any]],
    presets: dict[str, bool] | None = None,
    exempt_antigravity: bool = False,
    active_slot: int = 1,
    custom_domains: list[str] | str | None = None,
    routing_mode: str | None = None,
    dns_profile: str | None = None,
) -> dict[str, Any]:
    """预检所有已启用槽位 -> 写入 Script.js 与 clash-verge.yaml -> 命名管道强制热重载 -> 真回读断言已覆盖。"""
    ensure_data_dir()
    active = normalize_active_slots(slots)

    verified_slots_info: list[dict[str, Any]] = []
    in_active_working_relays: dict[str, list[int]] = {}

    for sl in active:
        probes = probe_relays_with_mihomo(sl["server"], sl["port"], sl["username"], sl["password"])
        ok_list = [r for r in probes if r["ok"]]
        if not ok_list:
            raise RuntimeError(
                f"预检拦截：【{sl['label']}】({sl['server']}:{sl['port']}) 所有机场跳板均无法连通（请检查 IP 是否有效、账密及端口），已拒绝写入保护不断网"
            )
        if not any(r["protocol"] == sl["type"] for r in ok_list):
            sl["type"] = ok_list[0]["protocol"]
        best_for_slot = next(r for r in ok_list if r["protocol"] == sl["type"])
        verified_slots_info.append({
            "slot_index": sl["slot_index"],
            "label": sl["label"],
            "node_name": sl["node_name"],
            "server": sl["server"],
            "port": sl["port"],
            "protocol": sl["type"],
            "best_relay": best_for_slot["relay"],
            "best_delay_ms": best_for_slot["delay_ms"],
        })
        for r in ok_list:
            if r["protocol"] == sl["type"] and r.get("in_active"):
                in_active_working_relays.setdefault(r["relay"], []).append(r["delay_ms"])

    # 找到当前激活订阅里能同时打通所有住宅出口且延迟最低的快节点（以防用户当前选在不通的美国Z02上）
    best_common_relay = ""
    common_candidates = [
        (rname, sum( dlist ) // len(dlist))
        for rname, dlist in in_active_working_relays.items()
        if len(dlist) == len(active)
    ]
    if common_candidates:
        common_candidates.sort(key=lambda x: x[1])
        best_common_relay = common_candidates[0][0]
    elif in_active_working_relays:
        best_common_relay = min(in_active_working_relays.items(), key=lambda kv: min(kv[1]))[0]

    updated_slots = []
    for raw_sl in slots:
        sl_copy = dict(raw_sl)
        for act in active:
            if str(sl_copy.get("server") or "").strip() == act["server"] and int(sl_copy.get("port") or 0) == act["port"]:
                sl_copy["type"] = act["type"]
        updated_slots.append(sl_copy)

    presets_final = presets or dict(DEFAULT_PRESETS)
    cur_saved_state = read_current_config()["state"]
    if custom_domains is None:
        custom_domains = cur_saved_state.get("custom_domains") or []
    mode_final = routing_mode if routing_mode in VALID_ROUTING_MODES else str(cur_saved_state.get("routing_mode") or "smart")
    if mode_final not in VALID_ROUTING_MODES:
        mode_final = "smart"
    dns_final, _ = resolve_dns_profile(dns_profile if dns_profile is not None else cur_saved_state.get("dns_profile"))
    cleaned_custom = normalize_custom_domains(custom_domains)
    STATE_FILE.write_text(
        json.dumps(
            {
                "takeover_enabled": True,
                "routing_mode": mode_final,
                "active_slot": active_slot,
                "slots": updated_slots,
                "exempt_antigravity": exempt_antigravity,
                "presets": presets_final,
                "custom_domains": cleaned_custom,
                "dns_profile": dns_final,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    js_code = generate_script_js(updated_slots, presets_final, exempt_antigravity, flclash_style=False, custom_domains=cleaned_custom, routing_mode=mode_final, dns_profile=dns_final)
    active_prof_path = _get_active_profile_yaml()
    raw_prof = yaml.safe_load(active_prof_path.read_text(encoding="utf-8")) or {}
    rendered = _run_node_transform(raw_prof, js_code)

    if SCRIPT_JS_PATH.exists():
        shutil.copy2(SCRIPT_JS_PATH, SCRIPT_JS_PATH.with_suffix(".js.prev_bak"))
    SCRIPT_JS_PATH.write_text(js_code, encoding="utf-8", newline="\n")

    cur_cv = yaml.safe_load(CLASH_VERGE_YAML_PATH.read_text(encoding="utf-8")) or {}
    header_keys = [
        "mode", "mixed-port", "allow-lan", "log-level", "ipv6",
        "external-controller", "secret", "unified-delay",
        "external-controller-cors", "profile", "tun",
        "external-controller-pipe", "hosts",
    ]
    final_cv: dict[str, Any] = {k: cur_cv[k] for k in header_keys if k in cur_cv}
    final_cv["mode"] = "rule"
    if "dns" in rendered:
        final_cv["dns"] = rendered["dns"]
    for opt_key in ("sniffer", "proxy-providers", "rule-providers"):
        if opt_key in rendered:
            final_cv[opt_key] = rendered[opt_key]
    final_cv["proxies"] = rendered["proxies"]
    final_cv["proxy-groups"] = rendered["proxy-groups"]
    final_cv["rules"] = rendered["rules"]

    full_yaml_text = "# Generated by Clash Verge\n\n" + yaml.safe_dump(final_cv, allow_unicode=True, sort_keys=False)
    CLASH_VERGE_YAML_PATH.write_text(full_yaml_text, encoding="utf-8", newline="\n")

    # 强制热重载内核：同时提供 path 与完整 payload，彻底杜绝旧缓存不覆盖！
    reload_body = json.dumps({"path": str(CLASH_VERGE_YAML_PATH), "payload": full_yaml_text}, ensure_ascii=False).encode("utf-8")
    code, err_body = _pipe_request("PUT", "/configs?force=true", reload_body)
    if code not in (200, 204):
        raise RuntimeError(f"Clash 内核热重载返回异常 HTTP {code}: {err_body[:200]}")
    _pipe_request("PATCH", "/configs", json.dumps({"mode": "rule"}).encode("utf-8"))

    # 决定默认激活哪个出口节点
    target_exit_node = active[0]["node_name"]
    for act in active:
        if act["slot_index"] == active_slot:
            target_exit_node = act["node_name"]
            break

    # 真回读校验：确认内核内存中的 🏠住宅出口 已真实覆盖为最新节点列表！
    live_state = get_live_exit_group_state()
    expected_names = [a["node_name"] for a in active]
    missing = [nm for nm in expected_names if nm not in (live_state.get("exit_all") or [])]
    if missing:
        raise RuntimeError(f"热重载后内核回读校验未命中新节点 {missing}，当前列表: {live_state.get('exit_all')}")

    # 若用户当前主选择组选中的实际叶子节点无法连通住宅出口，自动切换到已验证连通的顶层快节点选项
    main_grp = live_state.get("main_group") or ""
    main_now = live_state.get("main_now") or ""
    auto_switched_relay = ""
    all_live_after = _get_all_live_proxies()
    cur_leaf_after = _resolve_effective_leaf(main_now, all_live_after)
    if main_grp and best_common_relay and main_now and cur_leaf_after not in in_active_working_relays:
        valid_top_opt = _find_top_option_for_leaf(main_grp, best_common_relay, all_live_after)
        if valid_top_opt and valid_top_opt != main_now:
            qm = urllib.parse.quote(main_grp, safe="")
            put_code, _ = _pipe_request("PUT", f"/proxies/{qm}", json.dumps({"name": valid_top_opt}, ensure_ascii=False).encode("utf-8"))
            if put_code in (200, 204):
                _sync_profiles_selected({main_grp: valid_top_opt})
                auto_switched_relay = f"{main_now} -> {valid_top_opt}"

    # 显式将 🏠住宅出口 切至目标激活槽位并同步全部远程订阅 selected（消除跨订阅残留坏节点隐患）
    switch_live_exit(target_exit_node)

    # 保存进历史好 IP 台账
    try:
        hist = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        if not isinstance(hist, list):
            hist = []
    except Exception:
        hist = []

    for sl, vinfo in zip(active, verified_slots_info):
        hist = [h for h in hist if not (h.get("server") == sl["server"] and int(h.get("port") or 0) == sl["port"])]
        hist.insert(0, {
            "label": sl["label"],
            "server": sl["server"],
            "port": sl["port"],
            "username": sl["username"],
            "password": sl["password"],
            "type": sl["type"],
            "best_relay": vinfo["best_relay"],
            "best_delay_ms": vinfo["best_delay_ms"],
            "note": f"{sl['label']} · 跳板 {vinfo['best_relay']} ({vinfo['best_delay_ms']}ms)",
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
    HISTORY_FILE.write_text(json.dumps(hist[:20], ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "applied": True,
        "reload_http": code,
        "active_exit_node": target_exit_node,
        "auto_switched_relay": auto_switched_relay,
        "verified_slots": verified_slots_info,
        "live_group": get_live_exit_group_state(),
    }


def switch_routing_mode(mode: str) -> dict[str, Any]:
    """0.25 秒免预检极速切换三档分流模式：smart（智能分流） / global_proxy（全局机场兜底·AI仍锁住宅） / global_residential（整机纯住宅穿透）。"""
    if mode not in VALID_ROUTING_MODES:
        raise ValueError(f"不支持的分流模式: {mode}（可选: {VALID_ROUTING_MODES}）")
    ensure_data_dir()
    st = read_current_config()["state"]
    slots = st.get("slots") or []
    active = normalize_active_slots(slots)
    prev_live = get_live_exit_group_state()
    prev_exit = prev_live.get("exit_now") or ""
    prev_main_grp = prev_live.get("main_group") or ""
    prev_main_now = prev_live.get("main_now") or ""

    st["takeover_enabled"] = True
    st["routing_mode"] = mode
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")

    js_code = generate_script_js(
        slots=slots,
        presets=st.get("presets"),
        exempt_antigravity=bool(st.get("exempt_antigravity", False)),
        flclash_style=False,
        custom_domains=st.get("custom_domains"),
        routing_mode=mode,
        dns_profile=st.get("dns_profile"),
    )
    active_prof_path = _get_active_profile_yaml()
    raw_prof = _yaml_load(active_prof_path.read_text(encoding="utf-8")) or {}
    rendered = _run_node_transform(raw_prof, js_code)
    SCRIPT_JS_PATH.write_text(js_code, encoding="utf-8", newline="\n")

    cur_cv = _yaml_load(CLASH_VERGE_YAML_PATH.read_text(encoding="utf-8")) or {}
    header_keys = [
        "mode", "mixed-port", "allow-lan", "log-level", "ipv6",
        "external-controller", "secret", "unified-delay",
        "external-controller-cors", "profile", "tun",
        "external-controller-pipe", "hosts",
    ]
    final_cv: dict[str, Any] = {k: cur_cv[k] for k in header_keys if k in cur_cv}
    final_cv["mode"] = "rule"
    if "dns" in rendered:
        final_cv["dns"] = rendered["dns"]
    for opt_key in ("sniffer", "proxy-providers", "rule-providers"):
        if opt_key in rendered:
            final_cv[opt_key] = rendered[opt_key]
    final_cv["proxies"] = rendered["proxies"]
    final_cv["proxy-groups"] = rendered["proxy-groups"]
    final_cv["rules"] = rendered["rules"]

    full_yaml_text = "# Generated by Clash Verge\n\n" + yaml.safe_dump(final_cv, allow_unicode=True, sort_keys=False)
    CLASH_VERGE_YAML_PATH.write_text(full_yaml_text, encoding="utf-8", newline="\n")
    reload_body = json.dumps({"path": str(CLASH_VERGE_YAML_PATH), "payload": full_yaml_text}, ensure_ascii=False).encode("utf-8")
    code, err_body = _pipe_request("PUT", "/configs?force=true", reload_body)
    if code not in (200, 204):
        raise RuntimeError(f"切换分流模式热重载失败 HTTP {code}: {err_body[:200]}")
    _pipe_request("PATCH", "/configs", json.dumps({"mode": "rule"}).encode("utf-8"))

    if prev_main_grp and prev_main_now:
        qm = urllib.parse.quote(prev_main_grp, safe="")
        _pipe_request("PUT", f"/proxies/{qm}", json.dumps({"name": prev_main_now}, ensure_ascii=False).encode("utf-8"))

    want_idx = int(st.get("active_slot") or 1)
    default_exit = next((a["node_name"] for a in active if a["slot_index"] == want_idx), active[0]["node_name"])
    valid_exits = (get_live_exit_group_state().get("exit_all") or [])
    target_exit = prev_exit if prev_exit in valid_exits else default_exit
    switch_live_exit(target_exit)
    return {
        "routing_mode": mode,
        "reload_http": code,
        "live": get_live_exit_group_state(),
    }


def apply_rules_fast(
    presets: dict[str, Any] | None = None,
    exempt_antigravity: bool | None = None,
    custom_domains: list[str] | str | None = None,
    dns_profile: str | None = None,
) -> dict[str, Any]:
    """~0.3 秒免预检极速刷新分流网站规则与 DNS 方案（CSafe YAML + 零订阅重扫 → 重建 Script.js 热重载内核 → 保持出口与跳板 → 踢断旧连接）。"""
    t0 = time.perf_counter()
    ensure_data_dir()
    try:
        st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(st, dict):
            st = {}
    except Exception:
        st = read_current_config()["state"]

    slots = st.get("slots") or []
    active = normalize_active_slots(slots)

    cur_presets = dict(DEFAULT_PRESETS)
    if isinstance(st.get("presets"), dict):
        for k, v in st["presets"].items():
            cur_presets[k] = bool(v)
    if isinstance(presets, dict):
        for k, v in presets.items():
            cur_presets[k] = bool(v)
    st["presets"] = cur_presets

    if exempt_antigravity is not None:
        st["exempt_antigravity"] = bool(exempt_antigravity)
    else:
        st["exempt_antigravity"] = bool(st.get("exempt_antigravity", False))

    if custom_domains is not None:
        st["custom_domains"] = normalize_custom_domains(custom_domains)
    else:
        st["custom_domains"] = normalize_custom_domains(st.get("custom_domains") or [])

    dns_key, dns_spec = resolve_dns_profile(dns_profile if dns_profile is not None else st.get("dns_profile"))
    st["dns_profile"] = dns_key

    cur_mode = str(st.get("routing_mode") or "smart").strip()
    if cur_mode not in VALID_ROUTING_MODES:
        cur_mode = "smart"
    st["routing_mode"] = cur_mode
    st["takeover_enabled"] = True
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")

    prev_live = get_live_exit_group_state()
    prev_exit = prev_live.get("exit_now") or ""
    prev_main_grp = prev_live.get("main_group") or ""
    prev_main_now = prev_live.get("main_now") or ""

    js_code = generate_script_js(
        slots=slots,
        presets=st["presets"],
        exempt_antigravity=st["exempt_antigravity"],
        flclash_style=False,
        custom_domains=st["custom_domains"],
        routing_mode=cur_mode,
        dns_profile=dns_key,
    )
    active_prof_path = _get_active_profile_yaml()
    raw_prof = _yaml_load(active_prof_path.read_text(encoding="utf-8")) or {}
    rendered = _run_node_transform(raw_prof, js_code)
    SCRIPT_JS_PATH.write_text(js_code, encoding="utf-8", newline="\n")

    cur_cv = _yaml_load(CLASH_VERGE_YAML_PATH.read_text(encoding="utf-8")) or {}
    header_keys = [
        "mode", "mixed-port", "allow-lan", "log-level", "ipv6",
        "external-controller", "secret", "unified-delay",
        "external-controller-cors", "profile", "tun",
        "external-controller-pipe", "hosts",
    ]
    final_cv: dict[str, Any] = {k: cur_cv[k] for k in header_keys if k in cur_cv}
    final_cv["mode"] = "rule"
    if "dns" in rendered:
        final_cv["dns"] = rendered["dns"]
    for opt_key in ("sniffer", "proxy-providers", "rule-providers"):
        if opt_key in rendered:
            final_cv[opt_key] = rendered[opt_key]
    final_cv["proxies"] = rendered["proxies"]
    final_cv["proxy-groups"] = rendered["proxy-groups"]
    final_cv["rules"] = rendered["rules"]

    full_yaml_text = "# Generated by Clash Verge\n\n" + _yaml_dump(final_cv)
    CLASH_VERGE_YAML_PATH.write_text(full_yaml_text, encoding="utf-8", newline="\n")
    reload_body = json.dumps({"path": str(CLASH_VERGE_YAML_PATH), "payload": full_yaml_text}, ensure_ascii=False).encode("utf-8")
    code, err_body = _pipe_request("PUT", "/configs?force=true", reload_body)
    if code not in (200, 204):
        raise RuntimeError(f"刷新分流规则热重载失败 HTTP {code}: {err_body[:200]}")
    _pipe_request("PATCH", "/configs", json.dumps({"mode": "rule"}).encode("utf-8"))

    if prev_main_grp and prev_main_now:
        qm = urllib.parse.quote(prev_main_grp, safe="")
        _pipe_request("PUT", f"/proxies/{qm}", json.dumps({"name": prev_main_now}, ensure_ascii=False).encode("utf-8"))

    want_idx = int(st.get("active_slot") or 1)
    default_exit = next((a["node_name"] for a in active if a["slot_index"] == want_idx), active[0]["node_name"])
    exit_names = [a["node_name"] for a in active]
    if prev_main_grp and prev_main_grp not in exit_names:
        exit_names.append(prev_main_grp)
    target_exit = prev_exit if prev_exit in exit_names else default_exit
    qe = urllib.parse.quote(EXIT_GROUP, safe="")
    _pipe_request("PUT", f"/proxies/{qe}", json.dumps({"name": target_exit}, ensure_ascii=False).encode("utf-8"))
    _pipe_request("DELETE", "/connections")

    live_after = {
        "exit_now": target_exit,
        "exit_all": exit_names,
        "main_group": prev_main_grp,
        "main_now": prev_main_now,
        "routing_mode": cur_mode,
    }
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "elapsed_ms": elapsed_ms,
        "routing_mode": cur_mode,
        "reload_http": code,
        "presets": st["presets"],
        "google_residential": bool(st["presets"].get("google", True)),
        "exempt_antigravity": bool(st.get("exempt_antigravity", False)),
        "custom_domains": st["custom_domains"],
        "dns_profile": dns_key,
        "dns_label": dns_spec["label"],
        "connections_flushed": True,
        "live": live_after,
        "state": st,
    }


FACTORY_SCRIPT_JS = (
    "// Define main function (script entry)\n\n"
    "function main(config, profileName) {\n"
    "  return config;\n"
    "}\n"
)


def restore_clash_original() -> dict[str, Any]:
    """一键恢复如初：0 外网依赖，0.3 秒清空全局 Script.js 覆写与住宅节点，将 Clash Verge 彻底还原为纯净机场原始状态（保留工作台已存 IP 不丢失）。"""
    ensure_data_dir()
    cur_cfg = read_current_config()["state"]
    cur_cfg["takeover_enabled"] = False
    STATE_FILE.write_text(json.dumps(cur_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    # 1) 还原全局 Script.js 为官方出厂空白透传脚本
    if SCRIPT_JS_PATH.exists():
        shutil.copy2(SCRIPT_JS_PATH, SCRIPT_JS_PATH.with_suffix(".js.before_restore_bak"))
    SCRIPT_JS_PATH.write_text(FACTORY_SCRIPT_JS, encoding="utf-8", newline="\n")

    # 2) 读取当前激活订阅原始文件，并清理所有订阅下残留的住宅组 selected 记忆
    prof_doc = yaml.safe_load(PROFILES_YAML_PATH.read_text(encoding="utf-8")) or {}
    cur_uid = prof_doc.get("current")
    active_prof_name = str(cur_uid or "当前订阅")
    saved_main_sel: dict[str, str] = {}
    stale_group_names = {EXIT_GROUP, "🏠住宅出口-勿选", "🪜住宅中转", "⚡住宅中转-自动", "🪜住宅跳板"}

    for item in prof_doc.get("items") or []:
        if not isinstance(item, dict):
            continue
        if item.get("uid") == cur_uid and item.get("name"):
            active_prof_name = str(item["name"])
        sel = item.get("selected")
        if isinstance(sel, list):
            cleaned_sel = []
            for s in sel:
                if not isinstance(s, dict):
                    continue
                nm = str(s.get("name") or "")
                if nm in stale_group_names or nm.startswith("🏠"):
                    continue
                cleaned_sel.append(s)
                if item.get("uid") == cur_uid and nm and s.get("now"):
                    saved_main_sel[nm] = str(s["now"])
            item["selected"] = cleaned_sel

    PROFILES_YAML_PATH.write_text(yaml.safe_dump(prof_doc, allow_unicode=True, sort_keys=False), encoding="utf-8")

    # 3) 用未做任何住宅注入的纯净机场订阅重绘 clash-verge.yaml 并通过命名管道强制热重载
    active_prof_path = _get_active_profile_yaml()
    raw_prof = yaml.safe_load(active_prof_path.read_text(encoding="utf-8")) or {}

    cur_cv = yaml.safe_load(CLASH_VERGE_YAML_PATH.read_text(encoding="utf-8")) or {}
    header_keys = [
        "mode", "mixed-port", "allow-lan", "log-level", "ipv6",
        "external-controller", "secret", "unified-delay",
        "external-controller-cors", "profile", "tun",
        "external-controller-pipe", "hosts",
    ]
    final_cv: dict[str, Any] = {k: cur_cv[k] for k in header_keys if k in cur_cv}
    final_cv["dns"] = build_desktop_dns_config()
    for opt_key in ("sniffer", "proxy-providers", "rule-providers"):
        if opt_key in raw_prof:
            final_cv[opt_key] = raw_prof[opt_key]
    final_cv["proxies"] = raw_prof.get("proxies") or []
    final_cv["proxy-groups"] = raw_prof.get("proxy-groups") or []
    final_cv["rules"] = raw_prof.get("rules") or []

    full_yaml_text = "# Generated by Clash Verge\n\n" + yaml.safe_dump(final_cv, allow_unicode=True, sort_keys=False)
    CLASH_VERGE_YAML_PATH.write_text(full_yaml_text, encoding="utf-8", newline="\n")

    reload_body = json.dumps({"path": str(CLASH_VERGE_YAML_PATH), "payload": full_yaml_text}, ensure_ascii=False).encode("utf-8")
    code, err_body = _pipe_request("PUT", "/configs?force=true", reload_body)
    if code not in (200, 204):
        raise RuntimeError(f"恢复纯机场热重载返回异常 HTTP {code}: {err_body[:200]}")

    # 恢复原有机场主组选中项并断开旧住宅长连接
    for gname, target_now in saved_main_sel.items():
        qg = urllib.parse.quote(gname, safe="")
        _pipe_request("PUT", f"/proxies/{qg}", json.dumps({"name": target_now}, ensure_ascii=False).encode("utf-8"))
    _pipe_request("DELETE", "/connections")

    # 4) 强制真回读断言：内核内存中已彻底不存在 🏠住宅出口 与任何 🏠* 节点
    c_all, b_all = _pipe_request("GET", "/proxies")
    if c_all == 200 and b_all.strip().startswith("{"):
        all_proxies = (json.loads(b_all).get("proxies") or {})
        lingering = [k for k in all_proxies.keys() if k == EXIT_GROUP or str(k).startswith("🏠")]
        if lingering:
            raise RuntimeError(f"内核回读仍存在残留住宅项: {lingering}")

    return {
        "restored": True,
        "reload_http": code,
        "active_profile": active_prof_name,
        "live_group": get_live_exit_group_state(),
    }


def find_leaky_ip_rules(cv_doc: dict[str, Any]) -> list[str]:
    """确定性纯函数：扫描缺失 ,no-resolve 的 IP-CIDR / GEOIP / IP-ASN 及 ipcidr 型 RULE-SET 规则。"""
    ip_rulesets: set[str] = set()
    for rk, rv in (cv_doc.get("rule-providers") or {}).items():
        if isinstance(rv, dict) and str(rv.get("behavior") or "").lower() == "ipcidr":
            ip_rulesets.add(str(rk))
    leaky: list[str] = []
    for raw in (cv_doc.get("rules") or []):
        r = str(raw or "").strip()
        if not r:
            continue
        up = r.upper()
        needs_nr = up.startswith(("IP-CIDR,", "IP-CIDR6,", "GEOIP,", "IP-ASN,"))
        if not needs_nr and up.startswith("RULE-SET,"):
            parts = r.split(",")
            if len(parts) >= 2 and parts[1].strip() in ip_rulesets:
                needs_nr = True
        if needs_nr and not r.lower().endswith(",no-resolve"):
            leaky.append(r)
    return leaky


def live_status_check() -> dict[str, Any]:
    st = read_current_config()["state"]
    configured_ips = [
        str(s.get("server") or "").strip()
        for s in (st.get("slots") or [])
        if s.get("enabled") and str(s.get("server") or "").strip()
    ]
    live_grp = get_live_exit_group_state()
    mp = _get_clash_mixed_port()
    proxy_url = f"http://127.0.0.1:{mp}"

    r_ip = subprocess.run(
        ["curl.exe", "-s", "--max-time", "7", "-x", proxy_url, "https://api4.ipify.org"],
        capture_output=True, text=True, creationflags=CREATE_NO_WINDOW,
    )
    live_ip = r_ip.stdout.strip()

    r_g = subprocess.run(
        [
            "curl.exe", "-s", "--max-time", "12", "-x", proxy_url,
            "-o", "NUL", "-w", "%{http_code}|%{time_total}\n", "https://www.google.com/generate_204",
            "-o", "NUL", "-w", "%{http_code}|%{time_total}\n", "https://www.google.com/generate_204",
        ],
        capture_output=True, text=True, creationflags=CREATE_NO_WINDOW,
    )
    g_lines = [ln.strip() for ln in (r_g.stdout or "").splitlines() if "|" in ln]
    google_ok = False
    google_cold_ms = 0
    google_warm_ms = 0
    google_code = "ERR"
    if len(g_lines) >= 2:
        c1, t1 = g_lines[0].split("|", 1)
        c2, t2 = g_lines[1].split("|", 1)
        google_code = c2 or c1
        google_ok = (r_g.returncode == 0 and c1 == "204" and c2 == "204")
        try:
            google_cold_ms = max(1, int(float(t1) * 1000))
            google_warm_ms = max(1, int(float(t2) * 1000))
        except ValueError:
            pass
    google_ms = google_warm_ms or google_cold_ms

    ag_ok = False
    ag_detail = ""
    try:
        s = socket.create_connection(("127.0.0.1", mp), timeout=10)
        s.sendall(b"CONNECT daily-cloudcode-pa.googleapis.com:443 HTTP/1.1\r\nHost: daily-cloudcode-pa.googleapis.com:443\r\n\r\n")
        hdr = b""
        while b"\r\n\r\n" not in hdr:
            ch = s.recv(1)
            if not ch:
                break
            hdr += ch
        ctx = ssl.create_default_context()
        w = ctx.wrap_socket(s, server_hostname="daily-cloudcode-pa.googleapis.com")
        ag_ok = True
        ag_detail = f"TLS 握手正常 ({w.version()})"
        w.close()
    except Exception as exc:
        ag_detail = f"异常: {exc}"

    edge_base = Path(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\User Data"))
    protected_profiles: list[str] = []
    unprotected_profiles: list[str] = []
    if edge_base.exists():
        for pdir in sorted(edge_base.iterdir()):
            if not pdir.is_dir() or pdir.name not in ("Default", "Profile 1", "Profile 6", "Profile 8"):
                continue
            sp = pdir / "Secure Preferences"
            if not sp.exists():
                continue
            try:
                sd = json.loads(sp.read_text(encoding="utf-8", errors="replace"))
                ext = (((sd.get("extensions") or {}).get("settings") or {}).get("npeicpdbkakmehahjeeohfdhnlpdklia")) or {}
                pol = (ext.get("preferences") or {}).get("webrtc.ip_handling_policy")
                if pol == "disable_non_proxied_udp":
                    protected_profiles.append(pdir.name)
                else:
                    unprotected_profiles.append(pdir.name)
            except Exception:
                pass

    quic_disabled = False
    ls_path = edge_base / "Local State"
    if ls_path.exists():
        try:
            ls = json.loads(ls_path.read_text(encoding="utf-8", errors="replace"))
            exps = ((ls.get("browser") or {}).get("enabled_labs_experiments")) or []
            quic_disabled = any("enable-quic@2" in str(x).lower() for x in exps)
        except Exception:
            pass

    dns_leak_free = False
    dns_leak_detail = "未读取到运行规则"
    if CLASH_VERGE_YAML_PATH.exists():
        try:
            cv_doc = yaml.safe_load(CLASH_VERGE_YAML_PATH.read_text(encoding="utf-8", errors="replace")) or {}
            cv_rules = [str(x) for x in (cv_doc.get("rules") or [])]
            leaky_ip_rules = find_leaky_ip_rules(cv_doc)
            cur_rmode = _read_saved_routing_mode()
            has_geosite_cn = any(r.startswith("GEOSITE,cn,") for r in cv_rules)
            has_dns_probes = any("bash.ws," in r for r in cv_rules)
            if cur_rmode in ("global_proxy", "global_residential"):
                dns_leak_free = (len(leaky_ip_rules) == 0 and has_dns_probes)
                mode_cn = "全局机场兜底（AI仍锁住宅）" if cur_rmode == "global_proxy" else "全局纯住宅穿透"
                dns_leak_detail = f"已启用『{mode_cn}』，全网流量经加密代理解析，0 国内电信 DNS 泄露"
            else:
                dns_leak_free = (len(leaky_ip_rules) == 0 and has_geosite_cn and has_dns_probes)
                dns_leak_detail = (
                    "已封堵本机电信 DNS 泄露（GEOSITE,cn 离线分流 + 全部 IP/GEOIP/RULE-SET(ipcidr) 规则强制 no-resolve）"
                    if dns_leak_free
                    else f"存在 {len(leaky_ip_rules)} 条未加 no-resolve 的 IP 规则，点上方『预检并强制覆盖』一键修复"
                )
        except Exception as exc:
            dns_leak_detail = f"规则扫描失败: {exc}"

    takeover_active = bool(live_grp.get("exit_all"))
    if not takeover_active:
        ip_matched = bool(live_ip)
        exit_detail = (
            f"🛟 纯机场原貌（住宅未介入）｜ 当前出口 {live_ip or '超时'} ｜ 机场主组({live_grp.get('main_group')})={live_grp.get('main_now')}"
        )
        dns_ok_final = True
        dns_warn_final = True
        dns_detail_final = "当前为纯机场原生规则模式（重新启用住宅接管后自动开启电信 DNS 防漏加固）"
    else:
        clash_mode = _get_live_clash_mode()
        following_airport = live_grp.get("exit_now") == live_grp.get("main_group") and bool(live_grp.get("main_group"))
        ip_matched = bool(clash_mode == "rule" and live_ip and (following_airport or not configured_ips or live_ip in configured_ips))
        mode_warn = f" ⚠️ Clash 当前处于『{clash_mode}』模式导致分流规则被跳过（点上方预检热重载或任意出口按钮一键切回规则模式）！" if clash_mode != "rule" else ""
        exit_detail = (
            f"当前出口 {live_ip or '超时'} ｜ 🏠住宅出口={live_grp.get('exit_now') or '未加载'} ｜ 跳板({live_grp.get('main_group')})={live_grp.get('main_now')}{mode_warn}"
        )
        dns_ok_final = dns_leak_free
        dns_warn_final = False
        dns_detail_final = dns_leak_detail

    checks = [
        {
            "name": "实况出口与内核选中态",
            "ok": ip_matched,
            "detail": exit_detail,
        },
        {
            "name": "Google 连通链路（冷建连 vs 复用对话）",
            "ok": google_ok,
            "detail": (
                f"HTTP {google_code} · 复用长连接对话 {google_warm_ms}ms（首次冷握手 {google_cold_ms}ms）"
                if google_ok
                else "连接超时（请检查当前机场跳板节点是否可用）"
            ),
        },
        {
            "name": "Clash 本地 DNS 防泄漏",
            "ok": dns_ok_final,
            "warn": dns_warn_final,
            "detail": dns_detail_final,
        },
        {
            "name": "Antigravity 通道状态",
            "ok": ag_ok,
            "detail": ag_detail,
        },
        {
            "name": "Edge WebRTC 防漏状态",
            "ok": len(protected_profiles) > 0 and len(unprotected_profiles) == 0,
            "detail": f"已锁死防漏 ({', '.join(protected_profiles)})" if protected_profiles else "未检测到防漏策略",
        },
        {
            "name": "Edge QUIC (HTTP/3) 状态",
            "ok": True,
            "warn": not quic_disabled,
            "detail": "已关闭 QUIC" if quic_disabled else "建议在 edge://flags/#enable-quic 设为 Disabled",
        },
    ]
    return {
        "all_ok": all(c["ok"] for c in checks),
        "live_ip": live_ip,
        "google_cold_ms": google_cold_ms,
        "google_warm_ms": google_warm_ms,
        "configured_ips": configured_ips,
        "live_group": live_grp,
        "checks": checks,
    }


RISK_PROBE_KEYWORDS = (
    "sardine", "arkose", "funcaptcha", "socure", "sentilink", "alloy", "prove.com",
    "crossriver", "plaid", "persona", "fpjs", "fingerprint", "online-metrix",
    "castle.io", "sift", "hcaptcha", "challenges.cloudflare", "turnstile",
    "ipify", "ipinfo", "ipapi", "scamalytics", "proxycheck", "spur.us", "browserleaks",
)


def inspect_live_connections(filter_kw: str = "", browser_only: bool = False) -> dict[str, Any]:
    """实时拉取 Clash 内存连接表并执行确定性「主站住宅 vs 风控探针漏机房/直连」双 IP 分裂扫描。"""
    tun_enabled = False
    clash_mode = _get_live_clash_mode()
    if CLASH_VERGE_YAML_PATH.exists():
        try:
            cv = yaml.safe_load(CLASH_VERGE_YAML_PATH.read_text(encoding="utf-8", errors="replace")) or {}
            tun_enabled = bool((cv.get("tun") or {}).get("enable"))
        except Exception:
            pass

    code, body = _pipe_request("GET", "/connections")
    if code != 200 or not body.strip().startswith("{"):
        raise RuntimeError(f"无法读取 Clash /connections (HTTP {code})")

    raw_conns = (json.loads(body).get("connections") or [])
    kw = (filter_kw or "").strip().lower()
    items: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, int, str]] = set()
    non_residential_risk_leaks: list[dict[str, Any]] = []

    for c in raw_conns:
        md = c.get("metadata") or {}
        host = str(md.get("host") or md.get("sniffHost") or md.get("destinationIP") or "").strip()
        net = str(md.get("network") or "")
        dport = int(md.get("destinationPort") or 0)
        dip = str(md.get("destinationIP") or "")
        proc_raw = str(md.get("process") or md.get("processPath") or "")
        proc_name = Path(proc_raw).name if proc_raw else ""
        chains = [str(x) for x in (c.get("chains") or [])]
        rule_str = f"{c.get('rule') or ''}({c.get('rulePayload') or ''})"
        via_residential = any(x.startswith("🏠") for x in chains)

        if browser_only and proc_name and not any(b in proc_name.lower() for b in ("edge", "chrome", "firefox", "brave", "vivaldi", "arc")):
            continue
        if kw and kw not in host.lower() and kw not in proc_name.lower() and kw not in dip.lower() and kw not in str(chains).lower():
            continue

        dedup_k = (net, host, dport, chains[0] if chains else "")
        if dedup_k not in seen_keys:
            seen_keys.add(dedup_k)
            entry = {
                "network": net,
                "port": dport,
                "host": host,
                "dest_ip": dip,
                "rule": rule_str,
                "chains": chains,
                "via_residential": via_residential,
                "process": proc_name,
            }
            items.append(entry)
            h_low = host.lower()
            if not via_residential and any(rk in h_low for rk in RISK_PROBE_KEYWORDS):
                non_residential_risk_leaks.append(entry)

    return {
        "clash_mode": clash_mode,
        "tun_enabled": tun_enabled,
        "total_raw_connections": len(raw_conns),
        "matched_unique_count": len(items),
        "risk_probe_leaks": non_residential_risk_leaks,
        "items": items,
    }


def add_custom_domains_and_reload(domains: list[str], close_stale: bool = True) -> dict[str, Any]:
    """将新域名幂等追加入 custom_domains，0.25s 热重载进 Clash 内核，踢断旧机房连接并同步手机四件套。"""
    ensure_data_dir()
    cleaned_new = normalize_custom_domains(domains)
    if not cleaned_new:
        raise ValueError("未提供有效域名")

    cur_cfg = read_current_config()["state"]
    existing = normalize_custom_domains(cur_cfg.get("custom_domains") or [])
    merged = list(existing)
    added: list[str] = []
    for d in cleaned_new:
        if d not in merged:
            merged.append(d)
            added.append(d)

    cur_cfg["custom_domains"] = merged
    cur_cfg["takeover_enabled"] = True
    STATE_FILE.write_text(json.dumps(cur_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    cur_mode = _read_saved_routing_mode()
    reload_res = switch_routing_mode(cur_mode)

    closed_count = 0
    if close_stale:
        code, body = _pipe_request("GET", "/connections")
        if code == 200 and body.strip().startswith("{"):
            for c in (json.loads(body).get("connections") or []):
                md = c.get("metadata") or {}
                h = str(md.get("host") or md.get("sniffHost") or "").lower()
                if any(h == d or h.endswith("." + d) for d in cleaned_new):
                    cid = c.get("id")
                    if cid:
                        _pipe_request("DELETE", f"/connections/{cid}")
                        closed_count += 1

    return {
        "added_domains": added,
        "total_custom_domains": len(merged),
        "closed_stale_connections": closed_count,
        "reload": reload_res,
    }
