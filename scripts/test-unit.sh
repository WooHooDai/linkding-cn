#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

# 后端（含内核规则的跨语言校验）
uv run manage.py test bookmarks.tests

# 前端：单元测试 + 内核契约样本
npm run test:js
