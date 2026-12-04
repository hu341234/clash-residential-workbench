# Clash Residential Workbench

<p align="left">
  <img src="https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078D6?style=flat-square&logo=windows" alt="Platform Windows" />
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/Core-Clash%20Verge%20Rev%20%2F%20Mihomo-1f6f54?style=flat-square" alt="Clash Verge Rev / Mihomo" />
  <img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="MIT License" />
</p>

[界面预览](#界面预览) | [核心特性](#核心特性) | [3 步上手](#3-步上手) | [CLI 速查](#常用-cli-命令)

A lightweight local desktop workbench & CLI for **Clash Verge Rev / Mihomo** chained proxy (`dialer-proxy`) topology management, multi-subscription relay speed benchmarking, DNS/WebRTC leak diagnostics, and multi-device rule export (Windows / Shadowrocket / Bettbox / FlClash).

> **Disclaimer**: This repository is a local network configuration, proxy topology visualization, and DNS diagnostics tool for legitimate personal development and network testing. It does **not** include, distribute, or endorse any proxy subscriptions, residential IP providers, or account services.

---

## 界面预览

> 以下演示截图均采用 RFC 5737 示例地址（`203.0.113.x`）与模拟订阅数据渲染，展示真实界面与交互。

### 1. 跨订阅 4 线程真带宽测速与一键切跳板
![跨订阅真带宽测速与跳板选优](docs/screenshots/01-speedtest-dashboard.png)

### 2. 分流规则 0.3 秒极速刷新 + 4 档 DNS 切换与 1 秒并发实测
![分流网站规则与DNS方案切换](docs/screenshots/02-rules-and-dns.png)

### 3. 实况 6 项防漏总检（出口 IP / 冷热延迟 / DNS 零泄露 / WebRTC）
![实况6项防漏总检](docs/screenshots/03-live-health-check.png)

---

## 核心特性

**Clash Residential Workbench** 是面向 **Clash Verge Rev (Mihomo)** 用户的本地可视化链式出口工作台：让你无需手写复杂 YAML / JS，就能安全把静态 SOCKS5 / HTTP 落地节点串联到现有订阅上，并提供 **0.3 秒规则与 DNS 热重载**、**跨订阅 4 线程真实带宽测速**、**实时连接表双 IP 分裂检测**与**一键恢复纯订阅原貌**防自锁保护。

- **极简双层链式架构**：顶层仅注入一个 `🏠住宅出口` 选择组（支持双槽位 0.1 秒秒切），底层 `dialer-proxy` 自动跟随主选择组（`🔰 选择节点` / `🚀 节点选择` / 任意自定义组名），同时兼容普通 `proxies` 与 `proxy-providers`。
- **0.3 秒免预检极速刷新规则 + 断开旧连接**：
  - 在「② 分流网站规则」中随时开关任意站点预设（例如临时取消勾选 **Google 全家桶** 让浏览器切回港/台节点避开扫码验证），点右上角 **🔄 刷新分流规则并立即生效** 即可 ~0.3 秒热重载进 Mihomo 内核并自动 `DELETE /connections` 踢断旧长连接；
  - 即使取消勾选 Google 全家桶，只要未勾选「Antigravity 豁免」，仍自动锁定 `cloudcode-pa.googleapis.com` 走住宅出口防地区断连。
- **4 档可切换 DNS 解析方案 + 1 秒并发测速**：
  - 内置「阿里 + 腾讯双加密 DoH 双活」「纯腾讯 DNSPod DoH（彻底去阿里）」「国内极速 UDP（校园网防卡顿）」「海外仅 Google DoH（避开 CF 抖动）」四档零国内 DNS 泄露配置；
  - 一键并发实测 7 路真实 UDP + RFC 8484 二进制 DoH 延迟并给出推荐方案。
- **三档安全全局规避模式**（替代容易把敏感业务踢回机房 IP 的 Clash 原生 Global）：
  - `🧭 智能分流` / `🌐 全局机场兜底（AI 仍锁住宅）` / `🏠 全局纯住宅穿透`。
- **跨订阅 4 线程真实带宽测速**：隔离拉起临时 Mihomo 实例并发测试各订阅节点对落地出口的连通性与真实下载峰值速率，一键无缝切订阅并锁定出口。
- **实时连接表防泄露诊断**：直接读取 Clash 命名管道 `/connections`，自动抓出「主站走住宅、第三方风控探针漏走机房」的双 IP 分裂问题，并支持 `bash.ws` 真实 DNS 泄露核验。
- **三端一键导出 & 1 秒断网急救**：
  - 导出 Windows Clash Verge JS、iPhone Shadowrocket 二维码 + `.module` / `.conf`、安卓 Bettbox / FlClash JS 与带目录大纲的 Word 实战手册；
  - 独立桌面图标 **`Clash一键恢复原貌.lnk`**（0.3 秒清空全局覆写恢复纯订阅状态，已存槽位不丢失）。

---

## 3 步上手

### 前置依赖（Windows 10 / 11）

1. 已安装并运行 **Clash Verge Rev**（含 `verge-mihomo.exe`，工作台会自动探测常见安装路径，也可通过环境变量 `CLASH_MIHOMO_EXE` 指定）。
2. 已安装 **Python 3.10+** 与 **Node.js**（用于执行 Clash JS 覆写校验与二维码生成）。
3. 已安装 Microsoft Edge（Windows 自带，用于无地址栏轻量桌面窗口模式）。

### 安装与启动

```powershell
# 1. 克隆仓库并安装轻量依赖（仅 PyYAML / Pillow / python-docx）
git clone https://github.com/hu341234/clash-residential-workbench.git
cd clash-residential-workbench
pip install -r requirements.txt

# 2. 运行离线自检（验证语法、拓扑、4档 DNS 与本地服务，不修改本机 Clash 配置）
python verify_all.py --offline

# 3. 启动可视化工作台（可选：先生成两个桌面快捷方式）
python setup_desktop.py   # 可选：在桌面创建「住宅IP配置工作台.lnk」与「Clash一键恢复原貌.lnk」
start.bat                 # 无黑框启动，关窗即自动退出后台服务，零残留进程
```

---

## 常用 CLI 命令

```powershell
# 实况 6 项防漏与连通总检
python cli.py status

# 列出 Clash Verge 当前所有订阅
python cli.py profiles

# 跨订阅海外 4 线程真实带宽测速
python cli.py speedtest --scope all

# 0.3 秒快速切换 Google 路由或 DNS 方案并断开旧连接
python cli.py refresh-rules --google off --dns tencent_only

# 1 秒并发实测 7 路国内/海外 DNS 延迟
python cli.py dns-bench

# 实时连接表取证（排查双 IP 分裂）
python cli.py conns --browser-only

# 一键恢复 Clash 纯订阅原貌（保留已存槽位）
python cli.py restore
```

---

## 目录结构

```text
clash-residential-workbench/
├── core.py                 # 核心引擎：命名管道 IPC、链式拓扑生成、4档 DNS 方案与测速、多端导出
├── server.py               # 本地零框架 HTTP API 服务（随桌面窗口生命周期启停）
├── speed_finder.py         # 跨订阅隔离测速引擎（4 线程真实带宽 + 落地连通性双检）
├── manual_builder.py       # 带大纲目录与高清二维码的 Word / Markdown 实战手册生成器
├── cli.py                  # 命令行入口
├── launcher.pyw            # 无黑框单实例桌面启动器（Edge App 模式 + 关窗自动清理）
├── restore_now.pyw         # 独立一键恢复原貌急救入口
├── setup_desktop.py        # 跨机器生成 Windows 标准 .lnk 桌面快捷方式（纯 ctypes）
├── verify_all.py           # 离线 CI + 实机自动化验收门
├── start.bat               # Windows 双击快捷启动脚本
├── docs/screenshots/       # 脱敏界面预览截图
└── static/
    ├── index.html          # 单页可视化工作台前端（含左侧目录导航、双端响应式）
    └── qrcode.min.js       # 本地离线二维码库
```

---

## 安全与隐私说明

- 所有用户填入的代理地址、账号、密码及历史记录均仅保存在本地 `data/` 目录（已在 `.gitignore` 中排除），**不会上传任何第三方服务器**。
- 提交 PR 或二次分发前，请勿将 `data/`、`exports/`、`ui-app-profile/` 加入版本控制。

## 维护说明

本项目为个人自用工具开源，随缘维护，欢迎提交 Issue 反馈不同订阅格式兼容性，也欢迎直接提 PR！

## License

[MIT License](LICENSE)
