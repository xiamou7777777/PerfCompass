# -*- coding: utf-8 -*-
"""Run the real app on loopback with a synthetic upstream and temporary data."""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch


LARGE_CASE_IDS = range(3001, 3021)

# 这里只列可公开的合成场景；从 URL 传入的任意内容不能成为静态文件名或选择器。
MANUAL_SCENES = frozenset('''overview import task reports template metrics rules tiers templates results filters
    columns selection export workbook partial baseline ios connections format mcp pagination topbar device-fields
    device-params format-table features search task-filters platforms snapshot-expiry workbook-tools column-guide'''.split())


def manual_payload(scene):
    """构造真实报表、指标目录和结果表所需的纯演示数据，不从服务端存储或账号读取。"""
    from core import catalog, storage
    from core.fetch import ReportData
    from core.table import build_table

    if scene not in MANUAL_SCENES:
        raise ValueError('未知演示场景')
    def sample(n, os_name, title, model, label, fps, version):
        r = ReportData('00000000-0000-4000-8000-%012d' % n)
        r.platform = os_name
        r.meta = {'case_name': title, 'device': model, 'device_id': 'DEMO-%04d' % n, 'app_name': '演示应用',
                  'app_version': version, 'duration_sec': 90}
        r.all_stats = {'fps_avg': fps, 'fps_1_percent_low': fps-5, 'cpu_avg': 28,
                       'mem_use_avg': 620+n%50, 'mem_use_max': 730+n%50, 'ftime_stability_avg': 5}
        r.labels = [{'id':'scene', 'name':label, 'start':5, 'end':42, 'duration':37, 'stats':r.all_stats.copy()}]
        return r

    rows = [sample(101, 'Android', '启动回归 · Boot', 'Pixel 8', '冷启动', 60, '1.8.2'),
            sample(102, 'Android', '商店长跑 · Shop', 'Galaxy S24', '商店漫游', 46, '1.8.2'),
            sample(201, 'iOS', '启动回归 · Boot', 'iPhone 15', '冷启动', 59, '1.8.2')]
    if scene == 'baseline':
        rows.append(sample(103,'Android','商店长跑 · 复测','Galaxy S24','商店漫游',49,'1.8.3'))
    if scene == 'pagination':
        large = large_records(ReportData)
        rows = [large[str(n)] for n in [3001,3002]]
    platform = 'iOS' if scene == 'ios' else 'Android'
    chosen = [r for r in rows if r.platform == platform]
    selected = [{'report_id': r.report_id, 'all': False, 'labels':[label['id'] for label in r.labels]} for r in chosen]
    # 原始采集字段 fps_1_percent_low、mem_use_avg 经 catalog 映射成如下公开列 ID，
    # 与用户在参数面板勾出的列一致，不能把两类命名混用而让清洗器删掉列。
    columns = ['info:case_name','info:label','info:device','info:app_version','fps_avg','fps_1low','mem_avg','v:verdict']
    aliases = {}
    if scene in ('device-fields', 'device-params'):
        columns = ['info:case_name','info:label','info:device_model','info:device','info:serial','fps_avg']
        aliases = {'Pixel 8':'演示设备 A', 'Galaxy S24':'演示设备 B', 'iPhone 15':'演示设备 C'}
    tpl = storage.sanitize_template({
        'columns': columns,
        'formats': {'fps_avg':{'decimals':1},'mem_avg':{'decimals':2}} if scene in ('format','format-table') else {},
        'rules':[{'metric':'fps_avg','scope':'all','op':'ge','v1':55,'enabled':True}],
        'tiers':[{'name':'旗舰机','devices':['Galaxy S24']},{'name':'参考机','devices':['Pixel 8','iPhone 15']}],
    }, platform)
    return {'scene':scene, 'platform':platform, 'reports':[r.summary() for r in rows], 'selection':selected,
            'catalog':catalog.build_catalog(chosen, platform), 'template':tpl, 'aliases':aliases,
            'table':build_table(chosen,selected,tpl,aliases)}


def manual_page(index_html, scene):
    """夹具只负责装载固定样例；模板、样式、表格及对话框全部由实际发行版代码渲染。"""
    payload = json.dumps(manual_payload(scene), ensure_ascii=False).replace('<', r'\u003c')
    bootstrap = '<script type="application/json" id="manual-data">'+payload+'</script><script src="/fixture/manual-scene.js"></script>'
    return index_html.replace('</head>',bootstrap+'</head>',1)


def large_records(report_type):
    """Stable synthetic Android reports; each case ID and UUID resolve to the same object."""
    records = {}
    for index, number in enumerate(LARGE_CASE_IDS):
        rid = "00000000-0000-4000-8000-%012d" % number
        rep = report_type(rid)
        rep.platform = "Android"
        rep.meta = {"case_name": "大表回归 %02d" % (index + 1), "device": "演示设备 %d" % (index % 3 + 1),
                    "app_version": "1.0.%d" % index, "duration_sec": 500}
        for scene in range(50):
            fps = 60 - (index + scene) % 16
            stats = {"fps_avg": fps, "fps_1_percent_low": fps - 5, "fps_min": fps - 10,
                     "ftime_stability_avg": 5 + scene % 7, "cpu_avg": 30 + index,
                     "mem_use_avg": 500 + scene, "mem_use_max": 600 + scene}
            rep.labels.append({"id": "s%02d" % (scene + 1), "name": "场景 %02d" % (scene + 1),
                               "start": scene * 10, "end": (scene + 1) * 10, "duration": 10, "stats": stats})
        rep.all_stats = dict(rep.labels[0]["stats"])
        records[str(number)] = records[rid] = rep
    return records


FIXTURE_DIAGNOSTICS = """<details><summary>大表夹具诊断（只读）</summary>
<button type="button" id="fixture-read">读取当前显示指标</button>
<output id="fixture-output" aria-live="polite">尚未读取</output></details>
<script>
document.getElementById('fixture-read').addEventListener('click', () => {
  const rows = document.querySelectorAll('table.res tbody tr').length;
  const frames = document.querySelectorAll('iframe.univer-frame').length;
  const resources = performance.getEntriesByType('resource').filter(e => new URL(e.name).pathname.startsWith('/static/univer/')).length;
  const times = performance.getEntriesByType('measure').filter(e => e.name.startsWith('PerfCompass:'))
    .map(e => e.name + '=' + e.duration.toFixed(1) + ' ms').join('，');
  document.getElementById('fixture-output').textContent = '原表 DOM 行数=' + rows + '；工作簿 iframe=' + frames
    + '；父页工作簿资源请求=' + resources + '；浏览器 User Timing：' + (times || '尚无记录');
});
</script>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8875)
    parser.add_argument("--large", action="store_true", help="增加 20 份各 50 个场景的合成报告和只读诊断页")
    parser.add_argument("--manual", action="store_true", help="仅在本回环进程启用无凭据的手册配图场景")
    args = parser.parse_args()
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

        if args.large:
            from fastapi.responses import HTMLResponse
            records.update(large_records(fetch.ReportData))

            @web.app.get("/fixture/large", include_in_schema=False)
            def diagnostic_page():
                # 只在本回环夹具添加；读取真实页面的 DOM/Performance，不触发登录或业务动作。
                html = (Path(web.STATIC) / "index.html").read_text(encoding="utf-8")
                return HTMLResponse(html.replace("<body>", "<body>" + FIXTURE_DIAGNOSTICS, 1),
                                    headers={"Cache-Control": "no-store"})

        if args.manual:
            from fastapi import HTTPException
            from fastapi.responses import FileResponse, HTMLResponse

            @web.app.get('/fixture/manual-scene.js', include_in_schema=False)
            def manual_script():
                return FileResponse(Path(__file__).with_name('manual_scene_fixture.js'), media_type='text/javascript',
                                    headers={'Cache-Control':'no-store'})

            @web.app.get('/fixture/manual/{scene}', include_in_schema=False)
            def manual_scene(scene: str):
                if scene not in MANUAL_SCENES:
                    raise HTTPException(status_code=404, detail='未知手册场景')
                index = (Path(web.STATIC)/'index.html').read_text(encoding='utf-8')
                return HTMLResponse(manual_page(index, scene), headers={'Cache-Control':'no-store'})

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
            if args.manual:
                print('Manual fixture: http://127.0.0.1:%d/fixture/manual/overview' % args.port, flush=True)
            if args.large:
                print("Large fixture: 20 Android reports x 50 scenes, http://127.0.0.1:%d/fixture/large" % args.port,
                      flush=True)
                print("Paste these case IDs, one per line:\n" + "\n".join(map(str, LARGE_CASE_IDS)), flush=True)
            uvicorn.run(web.app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
