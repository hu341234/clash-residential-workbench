# -*- coding: utf-8 -*-
"""桌面一键恢复 Clash 原貌急救启动器 (restore_now.pyw)

零黑框、零外网请求、0.3 秒直通 Clash 命名管道卸载全部住宅代理覆写并恢复纯机场原始状态。
仅在交互式默认桌面弹出原生 MessageBoxW 终态反馈（自动化测试加 --headless 不弹窗）。
"""
from __future__ import annotations

import ctypes
import sys
import traceback
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import core


def show_box(title: str, text: str, is_error: bool = False) -> None:
    if "--headless" in sys.argv:
        return
    flags = (0x00000010 if is_error else 0x00000040) | 0x00040000  # MB_ICONERROR / MB_ICONINFORMATION | MB_TOPMOST
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, flags)
    except Exception:
        pass


def main() -> int:
    try:
        res = core.restore_clash_original()
        lg = res.get("live_group") or {}
        msg = (
            f"✅ 已将 Clash Verge 彻底恢复为纯机场原貌！\n\n"
            f"• 当前激活订阅：{res.get('active_profile')}\n"
            f"• 当前机场节点：{lg.get('main_group') or '默认'} = {lg.get('main_now') or '已恢复'}\n"
            f"• 住宅节点与 Script.js 覆写规则：已 100% 卸载清空\n\n"
            f"💡 你存好的美/日住宅 IP 账密仍安全保留在《住宅IP配置工作台》中，之后想重新启用时打开工作台点一下即可。"
        )
        show_box("🛟 Clash 一键恢复原貌 · 成功", msg, is_error=False)
        return 0
    except Exception as exc:
        err_msg = f"❌ 恢复失败：{exc}\n\n{traceback.format_exc()[-320:]}"
        show_box("🛟 Clash 一键恢复原貌 · 异常", err_msg, is_error=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
