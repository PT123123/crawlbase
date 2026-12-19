#!/usr/bin/env bash
# crawlbase — Linux / macOS / Git Bash 引导脚本
#
#   ./bootstrap.sh               装「轻量四档」（1 / 2 / 4 / 5）
#   ./bootstrap.sh --full        再加上第三档
#   ./bootstrap.sh --mirror      用国内镜像加速
#   ./bootstrap.sh --no-browsers 只装 Python 包
#
# 注意：第一档（OS 级模拟）的实现目前只支持 Windows（SendInput）。
#       在 Linux/macOS 上它会自动退到 pyautogui 后端，能力打折。

set -euo pipefail
cd "$(dirname "$0")"

FULL=0; MIRROR=0; NOBROWSERS=0
for arg in "$@"; do
  case "$arg" in
    --full) FULL=1 ;;
    --mirror) MIRROR=1 ;;
    --no-browsers) NOBROWSERS=1 ;;
    *) echo "未知参数：$arg" >&2; exit 2 ;;
  esac
done

step() { printf '\n=== %s ===\n' "$1"; }

step "检查 Python"
PY=""
for cand in python3.13 python3.12 python3.11 python3 python; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3,10) else 1)' 2>/dev/null; then
      PY="$cand"; break
    fi
  fi
done
[ -n "$PY" ] || { echo "需要 Python 3.10+" >&2; exit 1; }
echo "使用：$PY ($("$PY" -V 2>&1))"

if [ -x ".venv/bin/python" ]; then
  step "复用已有的 .venv"
else
  step "创建 .venv"
  "$PY" -m venv .venv
fi
VPY=".venv/bin/python"
"$VPY" -m pip install --upgrade pip --quiet

PIP_ARGS=()
[ "$MIRROR" = "1" ] && PIP_ARGS+=(-i https://pypi.tuna.tsinghua.edu.cn/simple)

TIERS=(tier5_protocol tier2_real_browser_cdp tier4_standard_automation tier1_os_sim harvest)
[ "$FULL" = "1" ] && TIERS+=(tier3_stealth_browser)

for t in "${TIERS[@]}"; do
  step "安装 $t"
  "$VPY" -m pip install ${PIP_ARGS+"${PIP_ARGS[@]}"} -r "$t/requirements.txt" || echo "（$t 有失败项，继续）"
done

if [ "$NOBROWSERS" = "0" ]; then
  [ "$MIRROR" = "1" ] && export PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright
  step "下载 Playwright Chromium"
  "$VPY" -m playwright install chromium || echo "（Chromium 下载失败，可稍后重试；用系统 Chrome/Edge 也能跑）"
  if [ "$FULL" = "1" ]; then
    step "下载 Patchright Chromium"
    "$VPY" -m patchright install chromium || true
  fi
fi

step "自检"
"$VPY" selftest.py

cat <<'EOF'

完成。用这个解释器调用各档：
  .venv/bin/python bridge.py --doctor
  .venv/bin/python bridge.py 5 fetch --param url=https://example.com

第三档未装的话，加 --full 再跑一次。
EOF
