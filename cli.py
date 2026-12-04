# -*- coding: utf-8 -*-
r"""住宅IP配置工作台命令行入口 (cli.py)

用法：
  python cli.py status
  python cli.py audit <IP> <PORT> [USER] [PASS]
  python cli.py set-slot <1|2> <IP> <PORT> <USER> <PASS> [--label 名称]
  python cli.py refresh-rules --google off --dns tencent_only
  python cli.py dns-bench
  python cli.py sync-bundle [--out-dir 目录]
"""
from __future__ import annotations

import argparse
import json
import sys

import core
import manual_builder
import speed_finder


def main() -> int:
    parser = argparse.ArgumentParser(description="住宅IP配置工作台 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="实况检查出口 IP、Google 冷/热双延迟、DNS防漏、反重力通道与 Edge WebRTC 防漏")
    sub.add_parser("restore", help="一键恢复如初：0.3 秒清空住宅接管，还原 Clash 纯机场原貌（保留已存 IP）")

    p_md = sub.add_parser("mode", help="0.2 秒切换分流模式：smart(智能分流) / global_proxy(全局机场兜底·AI仍锁住宅) / global_residential(整机纯住宅)")
    p_md.add_argument("routing_mode", choices=["smart", "global_proxy", "global_residential"])

    p_rr = sub.add_parser("refresh-rules", help="0.3 秒免预检极速刷新分流网站规则与 DNS 方案并断开旧连接（可临时开关 Google 走住宅或改走港/台机场）")
    p_rr.add_argument("--google", choices=["on", "off"], default="", help="可选：on=Google走住宅出口，off=Google改走普通机场（如台湾/香港节点避扫码）")
    p_rr.add_argument("--dns", choices=list(core.DNS_PROFILES.keys()), default="", help="可选：切换 DNS 解析方案（dual_doh/tencent_only/fast_udp_cn/google_stable）")

    sub.add_parser("dns-bench", help="并发实测阿里/腾讯/百度/Google/Cloudflare 真实 UDP 与 DoH 延迟并推荐最优方案")

    sub.add_parser("profiles", help="动态列出 Clash Verge 已导入的全部有效机场订阅、节点数与激活状态")

    p_spd = sub.add_parser("speedtest", help="实测当前、全部或指定 UID 订阅跳板的单跳延迟、住宅连通延迟与海外4线程真带宽")
    p_spd.add_argument("--scope", default="all", help="active(仅当前) / all(全局跨机场对比) / uid:<profile_uid>(单测指定新机场)")

    p_conns = sub.add_parser("conns", help="实时读取 Clash 内存连接表并自动检测主站与风控探针双 IP 分裂漏流")
    p_conns.add_argument("--filter", default="", help="按域名/IP/进程名过滤关键词（如 x.com 或 sardine）")
    p_conns.add_argument("--browser-only", action="store_true", help="仅过滤浏览器进程连接")

    p_add = sub.add_parser("add-domain", help="一键追加自定义域名进住宅出口、0.25s 热重载、踢断旧连接并同步手机四件套")
    p_add.add_argument("domains", nargs="+", help="要走住宅出口的一个或多个域名/URL")

    p_sw = sub.add_parser("switch-relay", help="一键将指定订阅节点设为当前跳板（支持跨订阅自动切换）")
    p_sw.add_argument("node_name")
    p_sw.add_argument("--profile-uid", default="")

    p_sync = sub.add_parser("sync-bundle", help="一键生成并同步全套手机文件（Bettbox JS + 小火箭 .conf + Word含二维码手册 + MD）")
    p_sync.add_argument("--out-dir", default=str(manual_builder.DEFAULT_BUNDLE_DIR), help="同步输出目录")

    p_audit = sub.add_parser("audit", help="5 秒并发体检单个住宅 IP 质量与跳板真实延迟")
    p_audit.add_argument("server")
    p_audit.add_argument("port", type=int)
    p_audit.add_argument("username", nargs="?", default="")
    p_audit.add_argument("password", nargs="?", default="")

    p_set = sub.add_parser("set-slot", help="更新槽位 1 或 2，热重载到 Clash Verge Rev 并自动同步手机端四件套")
    p_set.add_argument("slot", type=int, choices=[1, 2])
    p_set.add_argument("server")
    p_set.add_argument("port", type=int)
    p_set.add_argument("username")
    p_set.add_argument("password")
    p_set.add_argument("--label", default="")

    args = parser.parse_args()

    if args.cmd == "status":
        res = core.live_status_check()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["all_ok"] else 1

    if args.cmd == "restore":
        res = core.restore_clash_original()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("restored") else 1

    if args.cmd == "mode":
        res = core.switch_routing_mode(args.routing_mode)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "refresh-rules":
        presets_override = None
        if args.google in ("on", "off"):
            st = core.read_current_config()["state"]
            presets_override = dict(core.DEFAULT_PRESETS)
            presets_override.update(st.get("presets") or {})
            presets_override["google"] = (args.google == "on")
        res = core.apply_rules_fast(presets=presets_override, dns_profile=(args.dns or None))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "dns-bench":
        res = core.benchmark_dns_servers()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "profiles":
        res = {"profiles": speed_finder.list_clash_profiles_public()}
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "conns":
        res = core.inspect_live_connections(filter_kw=args.filter, browser_only=args.browser_only)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "add-domain":
        res = core.add_custom_domains_and_reload(args.domains, close_stale=True)
        bundle = None
        if manual_builder.DEFAULT_BUNDLE_DIR.exists():
            bundle = manual_builder.sync_bundle_to_dir()
        print(json.dumps({"result": res, "bundle": bundle}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "speedtest":
        res = speed_finder.benchmark_relay_speeds(scope=args.scope)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "switch-relay":
        res = speed_finder.switch_relay_node(profile_uid=args.profile_uid, node_name=args.node_name)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "sync-bundle":
        res = manual_builder.sync_bundle_to_dir(target_dir=args.out_dir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("synced") else 1

    if args.cmd == "audit":
        pwd = args.password
        if not pwd:
            st = core.read_current_config()["state"]
            pwd = next((s.get("password") for s in st.get("slots", []) if s.get("password")), "")
        res = core.audit_ip(args.server, args.port, args.username, pwd)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["evaluation"]["verdict"] != "FAIL" and res["working_count"] > 0 else 1

    if args.cmd == "set-slot":
        cfg = core.read_current_config()["state"]
        slots = cfg.get("slots") or []
        while len(slots) < 2:
            slots.append({"enabled": False})
        idx = args.slot - 1
        default_lbl = "🇺🇸 美国主力" if idx == 0 else "🇯🇵 日本出口"
        slots[idx] = {
            "id": f"slot{args.slot}",
            "enabled": True,
            "label": args.label or slots[idx].get("label") or default_lbl,
            "server": args.server,
            "port": args.port,
            "username": args.username,
            "password": args.password,
            "type": "socks5",
        }
        out = core.apply_to_clash_verge(
            slots=slots,
            presets=cfg.get("presets"),
            exempt_antigravity=bool(cfg.get("exempt_antigravity", False)),
            active_slot=int(cfg.get("active_slot") or 1),
            custom_domains=cfg.get("custom_domains"),
        )
        bundle = None
        if manual_builder.DEFAULT_BUNDLE_DIR.exists():
            bundle = manual_builder.sync_bundle_to_dir()
        print(json.dumps({"apply": out, "bundle": bundle}, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
