#!/usr/bin/env bash
# 团队首次拉取后，下载 LFS 资产并构建统一播放器。
set -euo pipefail
cd "$(dirname "$0")/.."
BOXAGENT_ROOT=$PWD
. "$BOXAGENT_ROOT/scripts/runtime-env.sh"
git lfs install --local
git lfs pull
install_options=(--frozen-lockfile)
if [[ -n ${BOXAGENT_PNPM_STORE:-} ]]; then
    install_options+=(--store-dir "$BOXAGENT_PNPM_STORE")
fi
pnpm install "${install_options[@]}"
pnpm --filter boxagent-vrm build
printf '%s\n' '3D 资源已准备完成，可以运行 ./启动桌宠.command。'
