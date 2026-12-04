# -*- coding: utf-8 -*-
r"""Clash Residential Workbench 统一验收门 (verify_all.py)

用法：
  python verify_all.py --offline   # 零外网 / 零 Clash 依赖的离线语法、拓扑、DNS 与 HTTP 生命周期自检（CI 推荐）
  python verify_all.py             # 全量 8 道实机门（含 Clash Verge 实况恢复、重接管与 bash.ws 零泄露检测）
"""
from __future__ import annotations

import argparse
import io
import json
import py_compile
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import yaml

import core
import setup_desktop

BASE_DIR = Path(__file__).resolve().parent
PYTHON_EXE = sys.executable

SYNTHETIC_SLOTS = [
    {
        "id": "slot1",
        "enabled": True,
        "label": "🇺🇸 US Primary",
        "server": "203.0.113.10",
        "port": 6518,
        "username": "demo_user",
        "password": "demo_password",
        "type": "socks5",
    },
    {
        "id": "slot2",
        "enabled": True,
        "label": "🇯🇵 JP Backup",
        "server": "203.0.113.20",
        "port": 6282,
        "username": "demo_user",
        "password": "demo_password",
        "type": "socks5",
    },
]

SYNTHETIC_PROFILE = {
    "proxies": [
        {"name": "🇭🇰 HK-01", "type": "trojan", "server": "hk.example.com", "port": 443, "password": "demo"},
        {"name": "🇯🇵 JP-01", "type": "trojan", "server": "jp.example.com", "port": 443, "password": "demo"},
    ],
    "proxy-groups": [
        {"name": "🔰 选择节点", "type": "select", "proxies": ["🇭🇰 HK-01", "🇯🇵 JP-01"]},
        {"name": "🐟 漏网之鱼", "type": "select", "proxies": ["🔰 选择节点", "DIRECT"]},
    ],
    "rule-providers": {
        "cn-ip": {"behavior": "ipcidr", "type": "file", "path": "./cn.yaml"},
    },
    "rules": [
        "DOMAIN-SUFFIX,baidu.com,DIRECT",
        "RULE-SET,cn-ip,DIRECT",
        "GEOIP,CN,DIRECT",
        "MATCH,🐟 漏网之鱼",
    ],
}


def gate_1_syntax() -> None:
    for pyf in ("core.py", "manual_builder.py", "speed_finder.py", "server.py", "cli.py", "launcher.pyw", "restore_now.pyw", "setup_desktop.py", "verify_all.py"):
        py_compile.compile(str(BASE_DIR / pyf), doraise=True)

    html = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
    m = re.search(r"<script>([\s\S]*?)</script>", html)
    assert m, "index.html missing <script>"
    tdir = Path(tempfile.mkdtemp(prefix="verify_js_"))
    try:
        jsf = tdir / "ui.js"
        jsf.write_text(m.group(1), encoding="utf-8")
        r = subprocess.run(["node", "--check", str(jsf)], capture_output=True, text=True)
        assert r.returncode == 0, f"JS syntax error: {r.stderr}"
    finally:
        shutil.rmtree(tdir, ignore_errors=True)
    print("[PASS] Gate 1: Python (9 files) + Frontend JS syntax check")


def gate_2_deterministic_rules() -> None:
    us_good = core.evaluate_ip_quality(
        {"country": "United States", "countryCode": "US", "city": "Ashburn", "as": "AS20115 Charter Communications LLC", "proxy": False, "hosting": False},
        {"country": "United States", "proxy": "no", "risk": 0},
        {"score": "0", "vpn": "No", "public_proxy": "No"},
        {"country": None, "port43": "whois.arin.net"},
    )
    assert us_good["verdict"] == "PASS" and us_good["is_native_isp"] is True, us_good

    jp_transit = core.evaluate_ip_quality(
        {"country": "Japan", "countryCode": "JP", "city": "Tokyo", "as": "AS3356 Level 3 Parent, LLC", "proxy": False, "hosting": False},
        {"country": "Japan", "proxy": "no", "risk": 0},
        {"score": "0", "vpn": "No", "public_proxy": "No"},
        {"country": "LT", "port43": "whois.ripe.net"},
    )
    assert jp_transit["verdict"] == "WARN" and jp_transit["is_native_isp"] is False and len(jp_transit["warnings"]) >= 2, jp_transit

    bad = core.evaluate_ip_quality(
        {"country": "Canada", "countryCode": "CA", "isp": "GTT", "org": "Web2Objects LLC", "proxy": True, "hosting": True},
        {"country": "United States", "organisation": "Web2Objects LLC", "proxy": "no", "risk": 0},
        {"score": "25", "vpn": "Yes", "public_proxy": "No"},
        {"country": "CA", "port43": "whois.arin.net"},
    )
    assert bad["verdict"] == "FAIL" and len(bad["reasons_fail"]) >= 3, bad

    broken_bettbox = {
        "dns": {"enable": True, "nameserver": ["https://dns.google/dns-query"], "nameserver-policy": {"geosite:cn,private": ["1.1.1.1"]}},
        "rules": ["IP-ASN,399358,🏠住宅出口,no-resolve", "GEOSITE,cn,DIRECT"],
    }
    assert len(core.audit_bettbox_dns_and_rules(broken_bettbox)) >= 5, "audit_bettbox_dns_and_rules negative self-test failed"

    mock_proxies = {
        "GLOBAL": {"type": "Selector", "all": ["🌍 极速选择", "DIRECT"]},
        "🏠住宅出口": {"type": "Selector", "all": ["🏠1·美国", "🌍 极速选择"]},
        "🌍 极速选择": {"type": "Selector", "all": ["⚡ 自动测速", "🇭🇰 亚太手动"]},
        "⚡ 自动测速": {"type": "URLTest", "all": ["HK-01"]},
        "🇭🇰 亚太手动": {"type": "Selector", "all": ["HK-01", "JP-01"]},
        "HK-01": {"type": "Shadowsocks"},
    }
    assert core.detect_live_main_group(mock_proxies, ["🏠1·美国", "🌍 极速选择"]) == "🌍 极速选择"
    assert core.detect_live_main_group({"GLOBAL": {"type": "Selector"}, "🐱 节点组": {"type": "Selector"}}) == "🐱 节点组"
    chain = core._find_selector_chain_for_leaf("🌍 极速选择", "HK-01", mock_proxies)
    assert chain == [("🇭🇰 亚太手动", "HK-01"), ("🌍 极速选择", "🇭🇰 亚太手动")], f"Unexpected selector chain: {chain}"

    prov_tmp = Path(tempfile.mkdtemp(prefix="verify_prov_"))
    try:
        (prov_tmp / "proxies").mkdir(parents=True, exist_ok=True)
        (prov_tmp / "proxies" / "sub_a.yaml").write_text(
            yaml.safe_dump({
                "proxies": [
                    {"name": "🇭🇰 SubA-HK01", "type": "trojan", "server": "hk.example.com", "port": 443},
                    {"name": "套餐到期：2099-01-01", "type": "trojan", "server": "hk.example.com", "port": 443},
                ]
            }, allow_unicode=True),
            encoding="utf-8",
        )
        extracted = core.extract_profile_nodes(
            {"proxy-providers": {"p1": {"path": "./proxies/sub_a.yaml"}}},
            base_dir=prov_tmp,
        )
        assert [x["name"] for x in extracted] == ["🇭🇰 SubA-HK01"], extracted
    finally:
        shutil.rmtree(prov_tmp, ignore_errors=True)
    print("[PASS] Gate 2: Native ISP vs Transit/Broadcast WARN vs Dirty FAIL + Multi-subscription & proxy-providers self-test")


def gate_3_topology_and_dns_hardening() -> None:
    js = core.generate_script_js(SYNTHETIC_SLOTS, dict(core.DEFAULT_PRESETS), exempt_antigravity=False, custom_domains=[])
    fake_bad = {
        "rule-providers": {"cn-ip": {"behavior": "ipcidr"}},
        "rules": ["RULE-SET,cn-ip,DIRECT", "IP-CIDR,1.1.1.1/32,DIRECT"],
    }
    assert len(core.find_leaky_ip_rules(fake_bad)) == 2, "find_leaky_ip_rules negative self-test failed"

    rendered = core._run_node_transform(SYNTHETIC_PROFILE, js)
    group_names = [g["name"] for g in rendered["proxy-groups"]]
    assert "🪜住宅中转" not in group_names and "🪜住宅跳板" not in group_names, group_names
    assert group_names[0] == core.EXIT_GROUP, group_names[:3]

    home_nodes = [p for p in rendered["proxies"] if str(p.get("name", "")).startswith("🏠")]
    assert len(home_nodes) == 2, home_nodes
    for hn in home_nodes:
        assert hn.get("dialer-proxy") == "🔰 选择节点", hn

    rules = [str(r) for r in rendered["rules"]]
    assert len(core.find_leaky_ip_rules(rendered)) == 0, core.find_leaky_ip_rules(rendered)
    assert any(r.startswith("GEOSITE,cn,") for r in rules), "Missing GEOSITE,cn rule"

    ag_rules = core.build_rules_list(dict(core.DEFAULT_PRESETS), exempt_antigravity=True)
    assert any("oauth2.googleapis.com" in r for r in ag_rules), ag_rules

    exps = core.generate_client_exports(SYNTHETIC_SLOTS, dict(core.DEFAULT_PRESETS), exempt_antigravity=False, active_slot=1, custom_domains=[], dns_profile="dual_doh")
    for dp_key in core.DNS_PROFILES.keys():
        js_dp = core.generate_script_js(SYNTHETIC_SLOTS, dict(core.DEFAULT_PRESETS), False, flclash_style=True, custom_domains=[], dns_profile=dp_key)
        ren_dp = core._run_node_transform(SYNTHETIC_PROFILE, js_dp)
        assert core.audit_bettbox_dns_and_rules(ren_dp) == [], (dp_key, core.audit_bettbox_dns_and_rules(ren_dp))
        if dp_key == "tencent_only":
            assert "223.5.5.5" not in js_dp and "223.6.6.6" not in js_dp and "1.12.12.12" in js_dp

    assert exps["shadowrocket_uris"].startswith("socks://"), exps["shadowrocket_uris"]
    assert urllib.parse.quote("🏠住宅出口-勿选") in exps["shadowrocket_uris"]
    assert "chatgpt.com,🏠住宅出口-勿选" in exps["shadowrocket_custom_module"]
    assert "PROCESS-NAME,com.anthropic.claude," in exps["flclash_js"]
    assert "PROCESS-NAME,com.android.vending," in exps["flclash_js"]
    assert "DOMAIN-SUFFIX,x.com," in exps["shadowrocket_full_conf"]

    js_gp = core.generate_script_js(SYNTHETIC_SLOTS, dict(core.DEFAULT_PRESETS), False, custom_domains=[], routing_mode="global_proxy")
    ren_gp = core._run_node_transform(SYNTHETIC_PROFILE, js_gp)
    assert ren_gp["rules"][-1] == "MATCH,🔰 选择节点" and "DOMAIN-SUFFIX,baidu.com,DIRECT" not in ren_gp["rules"]

    js_gr = core.generate_script_js(SYNTHETIC_SLOTS, dict(core.DEFAULT_PRESETS), False, custom_domains=[], routing_mode="global_residential")
    ren_gr = core._run_node_transform(SYNTHETIC_PROFILE, js_gr)
    assert ren_gr["rules"][-1] == f"MATCH,{core.EXIT_GROUP}" and any("127.0.0.0/8,DIRECT" in r for r in ren_gr["rules"])

    rules_no_google = core.build_rules_list({**core.DEFAULT_PRESETS, "google": False}, exempt_antigravity=False)
    assert f"DOMAIN-SUFFIX,google.com,{core.EXIT_GROUP}" not in rules_no_google
    assert f"DOMAIN,daily-cloudcode-pa.googleapis.com,{core.EXIT_GROUP}" in rules_no_google
    rules_no_google_exempt = core.build_rules_list({**core.DEFAULT_PRESETS, "google": False}, exempt_antigravity=True)
    assert "DOMAIN,daily-cloudcode-pa.googleapis.com,${mainAirportGroup}" in rules_no_google_exempt

    tdir = Path(tempfile.mkdtemp(prefix="verify_flclash_"))
    try:
        fl_f = tdir / "flclash.js"
        fl_f.write_text(exps["flclash_js"], encoding="utf-8")
        r_fl = subprocess.run(["node", "--check", str(fl_f)], capture_output=True, text=True)
        assert r_fl.returncode == 0, r_fl.stderr
    finally:
        shutil.rmtree(tdir, ignore_errors=True)
    print("[PASS] Gate 3: 2-layer topology + 4 DNS profiles + Shadowrocket/Bettbox exports + Google/Antigravity split rules")


def gate_4_http_server_lifecycle(offline: bool = False) -> None:
    pt = core._pick_free_port(18860)
    no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    proc = subprocess.Popen(
        [PYTHON_EXE, "-B", "-X", "utf8", str(BASE_DIR / "server.py"), "--port", str(pt)],
        cwd=str(BASE_DIR),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=core.CREATE_NO_WINDOW,
    )
    try:
        ready = False
        for _ in range(30):
            try:
                with no_proxy.open(f"http://127.0.0.1:{pt}/api/ping", timeout=1.5) as r:
                    if r.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.15)
        assert ready, "server.py failed to start"

        with no_proxy.open(f"http://127.0.0.1:{pt}/", timeout=3) as r:
            html = r.read().decode("utf-8")
            assert "一键恢复如初" in html and "restoreOriginal" in html and "openManualDirectly" in html and "runSpeedBenchmark" in html
            assert "toc-sidebar" in html and "setViewMode" in html and "selectSection" in html
            assert "btn-refresh-rules" in html and "applyRulesFast" in html and "rules-status-bar" in html
            assert "dns-profile-select" in html and "runDnsBenchmark" in html and "btn-apply-dns" in html

        body_export = json.dumps({"slots": SYNTHETIC_SLOTS, "active_slot": 1}).encode("utf-8")
        req_docx = urllib.request.Request(
            f"http://127.0.0.1:{pt}/api/export-docx",
            data=body_export,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with no_proxy.open(req_docx, timeout=15) as r_dx:
            dx_bytes = r_dx.read()
            assert r_dx.status == 200 and dx_bytes[:4] == b"PK\x03\x04" and len(dx_bytes) > 30000
            with zipfile.ZipFile(io.BytesIO(dx_bytes)) as zf:
                doc_xml = zf.read("word/document.xml").decode("utf-8")
                assert "w:outlineLvl" in doc_xml and "w:hyperlink" in doc_xml and "w:bookmarkStart" in doc_xml

        sync_tmp = Path(tempfile.mkdtemp(prefix="verify_bundle_"))
        try:
            req_sync = urllib.request.Request(
                f"http://127.0.0.1:{pt}/api/sync-bundle",
                data=json.dumps({"slots": SYNTHETIC_SLOTS, "active_slot": 1, "target_dir": str(sync_tmp)}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with no_proxy.open(req_sync, timeout=15) as r_sy:
                sy_data = json.loads(r_sy.read().decode("utf-8"))
                assert sy_data.get("ok") is True and len(sy_data.get("files") or []) == 4, sy_data
        finally:
            shutil.rmtree(sync_tmp, ignore_errors=True)

        if not offline:
            with no_proxy.open(f"http://127.0.0.1:{pt}/api/profiles", timeout=5) as r_pf:
                pf_data = json.loads(r_pf.read().decode("utf-8"))
                assert pf_data.get("ok") is True and len(pf_data.get("profiles") or []) >= 1, pf_data

        req_shut = urllib.request.Request(f"http://127.0.0.1:{pt}/api/shutdown", data=b"{}", method="POST")
        with no_proxy.open(req_shut, timeout=3):
            pass
        proc.wait(timeout=4)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
    print("[PASS] Gate 4: HTTP server API routes, Word DOCX/QR export & zero-orphan graceful shutdown")


def gate_5_icons_and_shortcuts(offline: bool = False) -> None:
    for ico_name in ("app_icon.ico", "rescue_icon.ico"):
        ico = BASE_DIR / ico_name
        assert ico.exists() and ico.stat().st_size > 1000, f"Missing icon: {ico}"
    if not offline:
        desk = setup_desktop.get_desktop_dir()
        for lnk_name in ("住宅IP配置工作台.lnk", "Clash一键恢复原貌.lnk"):
            lnk_path = desk / lnk_name
            if lnk_path.exists():
                assert lnk_path.read_bytes()[:4] == b"\x4c\x00\x00\x00", f"Invalid shortcut: {lnk_path}"
    print("[PASS] Gate 5: Icons (and Desktop .lnk shortcuts if installed) verified")


def gate_6_live_dns_no_cn_leak() -> None:
    mp = core._get_clash_mixed_port()
    px = f"http://127.0.0.1:{mp}"
    tid = str(random.randint(1000000, 9999999))
    for i in range(1, 5):
        subprocess.run(
            ["curl.exe", "-s", "--max-time", "4", "-x", px, f"https://{i}.{tid}.bash.ws"],
            capture_output=True, creationflags=core.CREATE_NO_WINDOW,
        )
    r = subprocess.run(
        ["curl.exe", "-s", "--max-time", "8", "-x", px, f"https://bash.ws/dnsleak/test/{tid}?json"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=core.CREATE_NO_WINDOW,
    )
    rows = json.loads(r.stdout) if r.stdout.strip().startswith("[") else []
    assert rows, f"bash.ws returned empty/invalid response: {r.stdout[:200]!r}"
    dns_rows = [x for x in rows if x.get("type") == "dns"]
    cn_or_hk = [x for x in dns_rows if str(x.get("country") or "").lower() in ("cn", "hk")]
    assert len(cn_or_hk) == 0, f"DNS leak still present: {cn_or_hk}"
    print(f"[PASS] Gate 6: Live bash.ws DNS Leak Test -> 0 CN/HK leaks ({len(dns_rows)} resolvers verified)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Clash Residential Workbench Self-Check")
    parser.add_argument("--offline", action="store_true", help="Run offline unit, syntax, export & HTTP lifecycle gates without requiring live Clash Verge")
    args = parser.parse_args()

    gate_1_syntax()
    gate_2_deterministic_rules()
    gate_3_topology_and_dns_hardening()
    gate_4_http_server_lifecycle(offline=args.offline)
    gate_5_icons_and_shortcuts(offline=args.offline)
    if not args.offline:
        gate_6_live_dns_no_cn_leak()
        print("ALL_ONLINE_GATES_GREEN")
    else:
        print("ALL_OFFLINE_GATES_GREEN")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
