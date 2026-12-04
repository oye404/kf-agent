#!/usr/bin/env python3
"""Seed the demo tenant: knowledge base, agent, web channel, visitor, order.

Idempotent — re-run it any time; rows are looked up by natural key and
reconciled instead of duplicated.

Usage::

    uv run python scripts/seed_demo.py
    uv run python scripts/seed_demo.py --no-index   # 离线 / 无 embedding
    uv run python scripts/seed_demo.py --json
"""

from __future__ import annotations

import asyncio

from kf_agent.demo.seed import main

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
