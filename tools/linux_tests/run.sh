#!/usr/bin/env bash
# 在限内存的 Docker 容器里跑 WSL/Linux 离线测试。用法（在仓库或任一 git worktree 内执行）：
#   tools/linux_tests/run.sh                          两套环境跑全部测试
#   tools/linux_tests/run.sh plain|ok [tests.test_x]  只跑一套环境，或只跑指定模块
# 环境变量：OKSP_TEST_MEMORY 总内存上限（如 6g，默认取 Docker 可用内存的一半，最多 12GB，不用 swap），
#           OKSP_TEST_JOBS 并行数（默认 4）。
# 多个终端或智能体同时调用时自动排队，任何时候只有一个容器在跑，总占用不超过上限。
set -euo pipefail
unset CDPATH
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
tree=$(git rev-parse --show-toplevel)
gitdir=$(cd "$(git rev-parse --git-common-dir)" && pwd)
key=$(cat "$here/Dockerfile" "$tree/requirements.txt" | sha256sum | cut -c1-12)
image=ok-sp-linux-tests:$key

total=$(docker info --format '{{.MemTotal}}' 2>/dev/null) || total=
if ! [[ $total =~ ^[1-9][0-9]*$ ]]; then
  echo '无法连接 Docker：请先安装并启动 Docker（WSL 需在 Docker Desktop 中开启对应发行版的集成）。' >&2
  exit 1
fi
memory=${OKSP_TEST_MEMORY:-}
if [ -z "$memory" ]; then
  mb=$(( total / 1048576 / 2 ))
  memory=$(( mb > 12288 ? 12288 : mb ))m
fi

# 锁路径不随环境变量变化，否则不同终端会各拿各的锁。
name=ok-sp-linux-tests-$(id -u)
exec 9>"/tmp/$name.lock"
flock -n 9 || { echo '另一组测试正在运行，排队等待…' >&2; flock 9; }

if ! docker image inspect "$image" >/dev/null 2>&1; then
  echo "首次使用或依赖有变化，构建 $image（需联网，约 2GB）…" >&2
  tar -c -C "$tree" requirements.txt -C "$here" Dockerfile | docker build -q -t "$image" - >&2
fi

# 上次脚本被强制结束时容器可能还在跑：等它自己结束，不强行终止。
if docker container inspect "$name" >/dev/null 2>&1; then
  echo '上一组测试的容器尚未结束，等待…' >&2
  docker wait "$name" >/dev/null 2>&1 || true
  docker rm "$name" >/dev/null 2>&1 || true
fi

# 仓库 .git 只读挂载；只有当前目录树可写（部分用例在 tests/ 下建临时目录）。容器不联网。
exec docker run --rm --init --name "$name" --network none --pids-limit 512 \
  --memory "$memory" --memory-swap "$memory" \
  --user "$(id -u):$(id -g)" --tmpfs /tmp:size=512m,mode=1777 \
  -v "$tree:$tree" -v "$gitdir:$gitdir:ro" -v "$here:/linux_tests:ro" -w "$tree" \
  "$image" python /linux_tests/suite.py -j "${OKSP_TEST_JOBS:-4}" "$@"
