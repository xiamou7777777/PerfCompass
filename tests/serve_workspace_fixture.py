# -*- coding: utf-8 -*-
"""Run the real app on loopback with a synthetic upstream and temporary data."""
import argparse
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8875)
    port = parser.parse_args().port
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory(prefix="perfdog-ui-fixture-") as data:
        os.environ["PERFDOG_DATA_DIR"] = data
        import app as web
        import uvicorn
        from core import fetch
        from perfdog_mcp import McpAuthError

        demo_token = "mcp_offline_demo"
        records = {}
        for number, platform, name, device, fps, label in (
            (101, "Android", "启动回归 · Boot", "Pixel 8", 60, "冷启动"),
            (102, "Android", "商店长跑 · Shop", "Galaxy S24", 46, "商店漫游"),
            (201, "iOS", "启动回归 · Boot", "iPhone 15", 59, "冷启动"),
        ):
            rid = "00000000-0000-4000-8000-%012d" % number
            rep = fetch.ReportData(rid)
            rep.platform = platform
            rep.meta = {"case_name": name, "device": device, "app_version": "1.8.2", "duration_sec": 90}
            rep.all_stats = {"fps_avg": fps, "cpu_app": 15, "mem_pss": 830}
            rep.labels = [{"id": "scene", "name": label, "start": 5, "end": 42, "duration": 37,
                           "stats": dict(rep.all_stats)}]
            records[str(number)] = records[rid] = rep

        def validate(token):
            if token != demo_token:
                raise McpAuthError("此离线服务只接受演示 token")

        def test_call(token, tool, *args, **kwargs):
            validate(token)
            if tool == "perfdog_list_tasks":
                return {"tasks": []}
            if tool in ("perfdog_list_cases", "perfdog_search_cases"):
                return {"cases": [], "count": 0}
            raise RuntimeError("此离线服务未提供工具: " + tool)

        def test_reports(token, inputs, **kwargs):
            validate(token)
            reports, errors = [], []
            for item in inputs:
                rep = records.get(item)
                if rep is None:
                    errors.append({"input": item, "error": "演示报告不存在"})
                else:
                    web.STORE.put(fetch.user_id(token), rep)
                    reports.append(rep)
            return reports, errors

        def forbid_network(*args, **kwargs):
            raise RuntimeError("离线演示不访问 PerfDog")

        with patch.object(web, "cached_call", test_call), patch.object(web.STORE, "load_many", test_reports), \
                patch.object(web, "make_client", forbid_network), patch.object(fetch, "make_client", forbid_network):
            print("Offline fixture only: mcp_offline_demo; cases 101, 102 (Android), 201 (iOS)", flush=True)
            uvicorn.run(web.app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
