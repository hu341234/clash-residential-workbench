# -*- coding: utf-8 -*-
"""住宅IP配置工作台 · 跳板与跨订阅真实测速选优引擎 (speed_finder.py)

解决痛点：
1. 告别手写临时测速脚本：直接在工作台前端一键测出「Clash 单跳绿字延迟(ms) + 跳住宅连通延迟(ms) + 海外多线程真实下载带宽(MB/s)」；
2. 消除测速失真：
   - 绝不走国内测速站（避免在 Rule 模式下直连测成自家宽带假高速）；
   - 跨订阅对比时按每个订阅均衡分配测速名额（不会因香港延迟数字小就挤掉美西高带宽订阅的测速名额）；
   - 逐节点独占带宽跑 4 路多源海外 CDN 大包（Apple / Cloudflare / Google / CacheFly）并扣除首包握手时间，还原真实峰值网速；
3. 支持同订阅 0.1s 秒切跳板，也支持跨订阅一键切换并自动锁死当前主力住宅出口不掉线。
"""
from __future__ import annotations

import concurrent.futures
import json
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import yaml

import core
import manual_builder

SPEED_URLS = (
    "https://mensura.cdn-apple.com/api/v1/gm/large",
    "https://speed.cloudflare.com/__down?bytes=12000000",
    "https://dl.google.com/chrome/install/GoogleChromeStandaloneEnterprise64.msi",
    "https://cachefly.cachefly.net/10mb.test",
)


def _clean_profile_display_name(raw_name: str, fallback_file: str = "") -> str:
    nm = (raw_name or fallback_file or "").strip()
    for suf in (".yaml", ".yml"):
        if nm.lower().endswith(suf) and len(nm) > len(suf):
            nm = nm[: -len(suf)]
    return nm or raw_name or fallback_file


def list_clash_profiles() -> tuple[str, list[dict[str, Any]]]:
    """动态扫描 Clash Verge profiles.yaml 中全部含代理节点的有效订阅列表（零硬编码机场名，支持换新机场与 proxy-providers）。"""
    if not core.PROFILES_YAML_PATH.exists():
        return ("", [])
    prof_doc = yaml.safe_load(core.PROFILES_YAML_PATH.read_text(encoding="utf-8", errors="replace")) or {}
    cur_uid = str(prof_doc.get("current") or "")
    out: list[dict[str, Any]] = []
    for item in prof_doc.get("items") or []:
        if not isinstance(item, dict):
            continue
        tp = str(item.get("type") or "").lower()
        fname = str(item.get("file") or "")
        if tp not in ("remote", "local") or not fname.endswith((".yaml", ".yml")):
            continue
        fpath = core.CLASH_DIR / "profiles" / fname
        if not fpath.exists() or fpath.stat().st_size < 300:
            continue
        node_cnt = 0
        try:
            doc = yaml.safe_load(fpath.read_text(encoding="utf-8", errors="replace")) or {}
            if isinstance(doc, dict):
                node_cnt = len(core.extract_profile_nodes(doc, core.CLASH_DIR))
        except Exception:
            node_cnt = 0
        if node_cnt <= 0:
            continue
        raw_nm = str(item.get("name") or fname)
        out.append({
            "uid": str(item.get("uid") or ""),
            "name": raw_nm,
            "display_name": _clean_profile_display_name(raw_nm, fname),
            "type": tp,
            "file": fname,
            "path": fpath,
            "node_count": node_cnt,
            "is_active": str(item.get("uid") or "") == cur_uid,
        })
    return (cur_uid, out)


def list_clash_profiles_public() -> list[dict[str, Any]]:
    """返回可安全 JSON 序列化的全部有效机场订阅元数据（供前端动态渲染跨订阅按钮与新机场单测胶囊）。"""
    _, items = list_clash_profiles()
    return [
        {
            "uid": p["uid"],
            "name": p["name"],
            "display_name": p["display_name"],
            "type": p["type"],
            "file": p["file"],
            "node_count": p["node_count"],
            "is_active": p["is_active"],
        }
        for p in items
    ]


def collect_speedtest_candidates(scope: str = "all", max_per_profile: int = 6) -> tuple[str, str, list[dict[str, Any]]]:
    """提取待测候选节点（scope='all' 全局扫描全部订阅 / 'active' 仅当前激活机场 / 'uid:<uid>' 指定单个新机场订阅）。"""
    cur_uid, profiles = list_clash_profiles()
    live_grp = core.get_live_exit_group_state()
    all_live = core._get_all_live_proxies()
    cur_leaf = core._resolve_effective_leaf(live_grp.get("main_now") or "", all_live)

    preferred_hints = ("香港", "新加坡", "台湾", "洛杉矶", "日本", "美国", "HK", "SG", "TW", "JP", "US")
    candidates: list[dict[str, Any]] = []

    if scope == "active":
        target_profiles = [p for p in profiles if p["is_active"]]
    elif scope.startswith("uid:"):
        want_uid = scope.split(":", 1)[1].strip()
        target_profiles = [p for p in profiles if p["uid"] == want_uid]
    else:
        target_profiles = list(profiles)
    if not target_profiles and profiles:
        target_profiles = profiles[:1]

    for prof in target_profiles:
        try:
            doc = yaml.safe_load(prof["path"].read_text(encoding="utf-8", errors="replace")) or {}
        except Exception:
            continue
        raw_nodes = core.extract_profile_nodes(doc, core.CLASH_DIR)

        def _rank(p_obj: dict[str, Any]) -> tuple[int, int]:
            nm = str(p_obj.get("name") or "")
            is_cur = 0 if (prof["is_active"] and cur_leaf and nm == cur_leaf) else 1
            reg = next((i for i, k in enumerate(preferred_hints) if k in nm), 99)
            return (is_cur, reg)

        raw_nodes.sort(key=_rank)
        for p in raw_nodes[:max_per_profile]:
            nm = str(p["name"]).strip()
            candidates.append({
                "profile_uid": prof["uid"],
                "profile_name": prof["name"],
                "profile_display": prof["display_name"],
                "in_active_profile": prof["is_active"],
                "is_current_relay": bool(prof["is_active"] and cur_leaf and nm == cur_leaf),
                "node_name": nm,
                "proxy_dict": dict(p),
            })

    return (cur_uid, cur_leaf, candidates)


def _measure_4stream_speed_mb_s(proxy_url: str, duration_sec: float = 2.8) -> float:
    """对单个代理端口并发发起 4 条多源海外大文件拉流，扣除首包握手耗时后汇总真实传输吞吐 (MB/s)。"""
    def _worker(stream_idx: int) -> tuple[float, float]:
        url = SPEED_URLS[stream_idx % len(SPEED_URLS)]
        sep = "&" if "?" in url else "?"
        r = subprocess.run(
            [
                "curl.exe", "-s", "-L", "-o", "NUL",
                "--max-time", f"{duration_sec:.1f}",
                "-x", proxy_url,
                "-w", "%{http_code}|%{size_download}|%{time_starttransfer}|%{time_total}",
                f"{url}{sep}r={stream_idx}_{int(time.time() * 1000)}",
            ],
            capture_output=True,
            text=True,
            creationflags=core.CREATE_NO_WINDOW,
        )
        parts = (r.stdout.strip() or "0|0|0|0").split("|")
        if len(parts) < 4 or parts[0] not in ("200", "206"):
            return (0.0, 0.0)
        try:
            sz = float(parts[1] or 0)
            ttfb = float(parts[2] or 0)
            tot = float(parts[3] or 0)
        except ValueError:
            return (0.0, 0.0)
        if sz <= 0:
            return (0.0, 0.0)
        xfer = max(0.15, tot - ttfb) if ttfb > 0 else max(0.15, tot)
        return (sz, xfer)

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        pairs = list(ex.map(_worker, range(4)))

    valid = [(sz, xf) for sz, xf in pairs if sz > 0 and xf > 0]
    if not valid:
        return 0.0
    total_bytes = sum(sz for sz, _ in valid)
    avg_window = max(xf for _, xf in valid)
    return round((total_bytes / avg_window) / 1048576.0, 2)


def benchmark_relay_speeds(scope: str = "all", max_per_profile: int = 5, top_speed_count: int = 6) -> dict[str, Any]:
    """一键评测候选跳板：1) 单跳绿字延迟(ms)  2) 跳住宅连通延迟(ms)  3) 按订阅均衡抽取 Top 节点实测海外 4 线程真带宽(MB/s)。"""
    if not core.MIHOMO_EXE.exists():
        raise RuntimeError(f"未找到 Mihomo 内核: {core.MIHOMO_EXE}")

    st = core.read_current_config()["state"]
    active_slots = core.normalize_active_slots(st.get("slots") or [])
    active_idx = int(st.get("active_slot") or 1)
    target_slot = next((s for s in active_slots if s["slot_index"] == active_idx), active_slots[0])

    cur_uid, cur_leaf, cands = collect_speedtest_candidates(scope=scope, max_per_profile=max_per_profile)
    if not cands:
        raise RuntimeError("未在 Clash Verge 订阅中找到可用代理节点")

    ctrl_port = core._pick_free_port(19600)
    direct_port_base = core._pick_free_port(19650)
    res_port_base = core._pick_free_port(19750)

    proxies_cfg: list[dict[str, Any]] = []
    listeners_cfg: list[dict[str, Any]] = []
    for idx, c in enumerate(cands):
        internal_relay = f"R_{idx}"
        internal_res = f"H_{idx}"
        p_relay = dict(c["proxy_dict"], name=internal_relay)
        p_res: dict[str, Any] = {
            "name": internal_res,
            "type": target_slot["type"],
            "server": target_slot["server"],
            "port": int(target_slot["port"]),
            "dialer-proxy": internal_relay,
        }
        if target_slot.get("username"):
            p_res["username"] = target_slot["username"]
            p_res["password"] = target_slot["password"]

        proxies_cfg.extend([p_relay, p_res])
        listeners_cfg.append({"name": f"LD_{idx}", "type": "mixed", "port": direct_port_base + idx, "listen": "127.0.0.1", "proxy": internal_relay})
        listeners_cfg.append({"name": f"LH_{idx}", "type": "mixed", "port": res_port_base + idx, "listen": "127.0.0.1", "proxy": internal_res})
        c["_internal_relay"] = internal_relay
        c["_direct_port"] = direct_port_base + idx
        c["_res_port"] = res_port_base + idx

    tdir = Path(tempfile.mkdtemp(prefix="homeport_speed_"))
    for mmdb in ("Country.mmdb", "geoip.metadb", "GeoSite.dat"):
        src = core.CLASH_DIR / mmdb
        if src.exists():
            shutil.copy2(src, tdir / mmdb)

    cfg = {
        "mode": "rule",
        "external-controller": f"127.0.0.1:{ctrl_port}",
        "secret": "",
        "unified-delay": True,
        "log-level": "silent",
        "ipv6": False,
        "dns": core.build_desktop_dns_config(),
        "proxies": proxies_cfg,
        "listeners": listeners_cfg,
        "rules": ["MATCH,DIRECT"],
    }
    cpath = tdir / "speed.yaml"
    cpath.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")

    no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    proc = subprocess.Popen(
        [str(core.MIHOMO_EXE), "-d", str(tdir), "-f", str(cpath)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=core.CREATE_NO_WINDOW,
    )
    try:
        ready = False
        for _ in range(30):
            try:
                with no_proxy.open(f"http://127.0.0.1:{ctrl_port}/version", timeout=1) as r:
                    if r.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.15)
        if not ready:
            raise RuntimeError("临时测速内核启动超时")

        def _probe_latency(c: dict[str, Any]) -> None:
            qname = urllib.parse.quote(c["_internal_relay"], safe="")
            d_url = f"http://127.0.0.1:{ctrl_port}/proxies/{qname}/delay?timeout=3500&url=" + urllib.parse.quote("https://www.gstatic.com/generate_204", safe="")
            try:
                with no_proxy.open(d_url, timeout=4.2) as resp:
                    jd = json.loads(resp.read().decode("utf-8", errors="replace"))
                    c["direct_delay_ms"] = int(jd.get("delay") or 0)
            except Exception:
                c["direct_delay_ms"] = 0

            t0 = time.time()
            r_res = subprocess.run(
                ["curl.exe", "-s", "--max-time", "4.5", "-x", f"http://127.0.0.1:{c['_res_port']}", "http://api.ipify.org"],
                capture_output=True, text=True, creationflags=core.CREATE_NO_WINDOW,
            )
            dt = int((time.time() - t0) * 1000)
            out_ip = r_res.stdout.strip()
            c["res_ok"] = (r_res.returncode == 0 and out_ip == target_slot["server"])
            c["res_delay_ms"] = dt if c["res_ok"] else 9999

        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
            list(ex.map(_probe_latency, cands))

        # 阶段 2：按订阅均衡分配带宽测速名额（多机场全局对比时自动按每家至少 3 个名额弹性扩容，确保换/加新机场也不会被低延迟旧节点挤掉名额）
        by_prof: dict[str, list[dict[str, Any]]] = {}
        for c in cands:
            if c.get("res_ok"):
                by_prof.setdefault(c["profile_uid"], []).append(c)

        eff_top_speed = max(top_speed_count, min(15, len(by_prof) * 3)) if len(by_prof) >= 2 else top_speed_count
        to_speedtest: list[dict[str, Any]] = []
        if by_prof:
            per_quota = max(1, eff_top_speed // len(by_prof))
            leftovers: list[dict[str, Any]] = []
            for p_list in by_prof.values():
                p_list.sort(key=lambda x: (0 if x["is_current_relay"] else 1, x["res_delay_ms"], x["direct_delay_ms"] or 9999))
                to_speedtest.extend(p_list[:per_quota])
                leftovers.extend(p_list[per_quota:])
            if len(to_speedtest) < eff_top_speed and leftovers:
                leftovers.sort(key=lambda x: (x["res_delay_ms"], x["direct_delay_ms"] or 9999))
                to_speedtest.extend(leftovers[: eff_top_speed - len(to_speedtest)])

        tested_ids = {id(x) for x in to_speedtest}
        for c in to_speedtest:
            c["speed_mb_s"] = _measure_4stream_speed_mb_s(f"http://127.0.0.1:{c['_direct_port']}", duration_sec=2.8)
            c["speed_tested"] = True

        for c in cands:
            if id(c) not in tested_ids:
                c["speed_mb_s"] = 0.0
                c["speed_tested"] = False

        results: list[dict[str, Any]] = []
        prof_summary_map: dict[str, dict[str, Any]] = {}
        for c in cands:
            spd = float(c.get("speed_mb_s") or 0.0)
            puid = c["profile_uid"]
            if puid not in prof_summary_map:
                prof_summary_map[puid] = {
                    "uid": puid,
                    "name": c["profile_name"],
                    "display_name": c.get("profile_display") or _clean_profile_display_name(c["profile_name"]),
                    "is_active": bool(c["in_active_profile"]),
                    "candidate_count": 0,
                    "ok_count": 0,
                }
            prof_summary_map[puid]["candidate_count"] += 1
            if c.get("res_ok"):
                prof_summary_map[puid]["ok_count"] += 1
            results.append({
                "profile_uid": puid,
                "profile_name": c["profile_name"],
                "profile_display": c.get("profile_display") or _clean_profile_display_name(c["profile_name"]),
                "in_active_profile": c["in_active_profile"],
                "is_current_relay": c["is_current_relay"],
                "node_name": c["node_name"],
                "direct_delay_ms": int(c.get("direct_delay_ms") or 0),
                "res_ok": bool(c.get("res_ok")),
                "res_delay_ms": int(c.get("res_delay_ms") or 9999),
                "speed_tested": bool(c.get("speed_tested")),
                "speed_mb_s": spd,
                "speed_mbps": round(spd * 8.0, 1),
            })

        results.sort(
            key=lambda r: (
                0 if r["res_ok"] else 1,
                0 if r["speed_tested"] else 1,
                -r["speed_mb_s"],
                r["res_delay_ms"],
                r["direct_delay_ms"] or 9999,
            )
        )
        return {
            "scope": scope,
            "target_exit": f"{target_slot['label']} ({target_slot['server']})",
            "active_profile_uid": cur_uid,
            "current_relay_leaf": cur_leaf,
            "profiles_tested": list(prof_summary_map.values()),
            "all_profiles": list_clash_profiles_public(),
            "items": results,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
        shutil.rmtree(tdir, ignore_errors=True)


def switch_relay_node(profile_uid: str, node_name: str) -> dict[str, Any]:
    """一键将指定节点设为当前 Clash 跳板（支持同订阅 0.1s 秒切，也支持跨订阅自动切换并锁死主力住宅出口）。"""
    if not node_name:
        raise ValueError("节点名称不能为空")

    cur_uid, profiles = list_clash_profiles()
    cross_profile = bool(profile_uid and profile_uid != cur_uid)

    if cross_profile:
        target_prof = next((p for p in profiles if p["uid"] == profile_uid), None)
        if not target_prof:
            raise ValueError(f"未找到目标订阅 UID: {profile_uid}")
        prof_doc = yaml.safe_load(core.PROFILES_YAML_PATH.read_text(encoding="utf-8")) or {}
        prof_doc["current"] = profile_uid
        core.PROFILES_YAML_PATH.write_text(yaml.safe_dump(prof_doc, allow_unicode=True, sort_keys=False), encoding="utf-8")

        st = core.read_current_config()["state"]
        if st.get("takeover_enabled", True):
            core.apply_to_clash_verge(
                slots=st["slots"],
                presets=st.get("presets"),
                exempt_antigravity=bool(st.get("exempt_antigravity", False)),
                active_slot=int(st.get("active_slot") or 1),
                custom_domains=st.get("custom_domains"),
            )
            if manual_builder.DEFAULT_BUNDLE_DIR.exists():
                manual_builder.sync_bundle_to_dir()

    live_state = core.get_live_exit_group_state()
    main_grp = live_state.get("main_group") or ""
    if not main_grp:
        raise RuntimeError("未在运行中 Clash 内核找到主选择组（请确认 Clash Verge 已启动且当前订阅包含 Selector 节点选择组）")

    all_live = core._get_all_live_proxies()
    chain = core._find_selector_chain_for_leaf(main_grp, node_name, all_live)
    if not chain:
        raise RuntimeError(f"主选择组 {main_grp} 及其子组中未找到节点 {node_name}")

    updates: dict[str, str] = {}
    top_opt = node_name
    for grp_name, opt_val in chain:
        q_grp = urllib.parse.quote(grp_name, safe="")
        c_grp, b_grp = core._pipe_request("PUT", f"/proxies/{q_grp}", json.dumps({"name": opt_val}, ensure_ascii=False).encode("utf-8"))
        if c_grp not in (200, 204):
            raise RuntimeError(f"切换分组 {grp_name} -> {opt_val} 失败 (HTTP {c_grp}): {b_grp[:120]}")
        updates[grp_name] = opt_val
        if grp_name == main_grp:
            top_opt = opt_val

    st_after = core.read_current_config()["state"]
    if st_after.get("takeover_enabled", True):
        act_slots = core.normalize_active_slots(st_after.get("slots") or [])
        want_idx = int(st_after.get("active_slot") or 1)
        want_node = next((a["node_name"] for a in act_slots if a["slot_index"] == want_idx), act_slots[0]["node_name"])
        q_exit = urllib.parse.quote(core.EXIT_GROUP, safe="")
        core._pipe_request("PUT", f"/proxies/{q_exit}", json.dumps({"name": want_node}, ensure_ascii=False).encode("utf-8"))
        updates[core.EXIT_GROUP] = want_node

    core._ensure_rule_mode_live()
    core._pipe_request("DELETE", "/connections")
    core._sync_profiles_selected(updates, sync_exit_across_all=True)

    new_live = core.get_live_exit_group_state()
    new_leaf = core._resolve_effective_leaf(new_live.get("main_now") or "", core._get_all_live_proxies())
    return {
        "switched_relay": new_leaf or node_name,
        "top_group_option": top_opt,
        "cross_profile_switched": cross_profile,
        "live": new_live,
    }
