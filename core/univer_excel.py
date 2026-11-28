# -*- coding: utf-8 -*-
"""Local open-source Univer snapshot -> XLSX bridge (no commercial conversion service).

Never trusts the browser's source values. The route rebuilds the authorized report table;
this module checks stable row/column identities against it before writing any workbook.
Analysis cells can contain local, allowlisted Excel formulas, not DDE/external formulas.
"""
from __future__ import annotations
import io
import json
import math
import re
from typing import Any, Dict
from urllib.parse import urlsplit
from openpyxl import Workbook
from openpyxl.formula import Tokenizer
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.styles.differential import DifferentialStyle
from openpyxl.formatting.rule import Rule, ColorScale, DataBar, FormatObject
from openpyxl.worksheet.filters import FilterColumn, Filters, CustomFilters, CustomFilter
from openpyxl.utils import get_column_letter
from openpyxl.workbook.properties import CalcProperties

SOURCE_ID = "pd-source"
MAX_CELLS = 500000
MAX_BYTES = 30 * 1024 * 1024
SAFE_FUNCTIONS = set("SUM SUMIF SUMIFS SUMPRODUCT AVERAGE AVERAGEIF AVERAGEIFS MIN MAX COUNT COUNTA COUNTBLANK COUNTIF COUNTIFS IF IFS IFERROR IFNA AND OR NOT TRUE FALSE ROUND ROUNDUP ROUNDDOWN ABS INT MOD POWER SQRT CEILING FLOOR TRUNC SIGN SUBTOTAL AGGREGATE MEDIAN MODE STDEV STDEV.S STDEV.P VAR VAR.S VAR.P PERCENTILE PERCENTILE.INC PERCENTILE.EXC QUARTILE QUARTILE.INC RANK RANK.EQ LARGE SMALL CONCAT CONCATENATE TEXTJOIN LEFT RIGHT MID LEN TRIM CLEAN UPPER LOWER SUBSTITUTE REPLACE FIND SEARCH VALUE TEXT EXACT DATE YEAR MONTH DAY TODAY NOW TIME HOUR MINUTE SECOND DATEDIF DAYS EDATE EOMONTH WEEKDAY WEEKNUM VLOOKUP HLOOKUP XLOOKUP INDEX MATCH XMATCH CHOOSE ROW COLUMN ROWS COLUMNS OFFSET ADDRESS ISBLANK ISNUMBER ISTEXT ISERROR ISNA N NA TRANSPOSE FILTER SORT UNIQUE SEQUENCE".split())
BORDERS = {0:None,1:"thin",2:"hair",3:"dotted",4:"dashed",5:"dashDot",6:"dashDotDot",7:"double",8:"medium",9:"mediumDashed",10:"mediumDashDot",11:"mediumDashDotDot",12:"slantDashDot",13:"thick"}


def _value(cell: Dict[str, Any]) -> Any:
    p = cell.get("p")
    if p is not None:
        body = p.get("body") if isinstance(p, dict) else None
        text = body.get("dataStream") if isinstance(body, dict) else None
        if not isinstance(text, str):
            raise ValueError("无效富文本单元格")
        return text[:-2] if text.endswith("\r\n") else text
    return cell.get("v")


def source_value(cell, column):
    if column.get("kind") == "metric":
        v = cell.get("v")
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None
    v = cell.get("t", cell.get("v"))
    return "" if v is None else str(v)


def _equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) == type(b) and a == b
    return a == b and ((isinstance(a, (int, float)) and isinstance(b, (int, float))) or type(a) == type(b))


def validate_source(snapshot: Dict[str, Any], table: Dict[str, Any]) -> None:
    s = snapshot.get("sheets", {}).get(SOURCE_ID)
    if not s or s.get("name") != "原始数据":
        raise ValueError("原始数据页不可删除或重命名")
    expected = {}
    columns = table["columns"]
    for c, col in enumerate(columns):
        expected[("header", "group", col["id"])] = (0, c, col.get("group") or "")
        expected[("header", "label", col["id"])] = (1, c, col["label"])
    for row in table["rows"]:
        key = row.get("key") or "|".join(str(x or "") for x in (row.get("account_id"), row.get("report_id"), row.get("label_id")))
        for c, col in enumerate(columns):
            expected[("data", key, col["id"])] = (None, c, source_value(row["cells"][c], col))
    labels = next((cells for r, cells in (s.get("cellData") or {}).items() if int(r) == 1), {})
    order = [(labels.get(c) or labels.get(str(c)) or {}).get("custom", {}).get("pdColumn") for c in range(len(columns))]
    if len(set(order)) != len(columns) or set(order) != {col["id"] for col in columns}:
        raise ValueError("原始列集合或列标识已改变，不能导出")
    positions = {cid: c for c, cid in enumerate(order)}
    seen = set()
    for r, cells in (s.get("cellData") or {}).items():
        row_key = None
        for c, cell in cells.items():
            if not cell:
                continue
            custom = cell.get("custom") or {}
            k = ("header", custom["pdHeader"], custom.get("pdColumn")) if "pdHeader" in custom else ("data", custom.get("pdRow"), custom.get("pdColumn"))
            value = _value(cell)
            if k not in expected:
                if custom or value not in (None, "") or cell.get("f") or cell.get("si"):
                    raise ValueError("原始数据页不能新增或替换数值")
                continue
            er, ec, ev = expected[k]
            if k in seen or int(c) != positions.get(k[-1]) or (er is not None and int(r) != er) or cell.get("f") or cell.get("si") or not _equal(value, ev):
                raise ValueError("原始报告值或列标识已改变，请在分析页编辑")
            if er is None:
                if int(r) < 2 or (row_key is not None and row_key != k[1]):
                    raise ValueError("原始数据被部分列排序，报告行关联已错位")
                row_key = k[1]
            seen.add(k)
    if seen != set(expected):
        raise ValueError("原始数据不完整，不能导出")


def _formula(value: str) -> str:
    if not isinstance(value, str) or not value.startswith("=") or len(value) > 4096 or any(ch in value for ch in "[]|\x00\r\n"):
        raise ValueError("公式无效或包含外部引用")
    try:
        for token in Tokenizer(value).items:
            if token.type == "FUNC" and token.subtype == "OPEN":
                name = token.value[:-1].upper()
                if name not in SAFE_FUNCTIONS:
                    raise ValueError("公式函数不在安全列表：" + name)
            if token.type == "OPERAND" and token.subtype == "RANGE" and re.search(r"https?:|file:|\\|\[|\]", token.value, re.I):
                raise ValueError("不支持外部工作簿公式")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("公式语法无效") from exc
    return value


def _index(key, maximum):
    if not re.fullmatch(r"0|[1-9][0-9]*", str(key)) or int(key) >= maximum:
        raise ValueError("无效工作簿行列索引")
    return int(key)


def _url(value):
    if not isinstance(value, str) or len(value) > 4096 or any(ord(c) < 32 for c in value):
        raise ValueError("无效链接")
    p = urlsplit(value)
    if p.scheme.lower() not in ("http", "https") or not p.hostname or p.username or p.password:
        raise ValueError("仅允许 HTTP/HTTPS 超链接")
    return value


def validate_snapshot(snapshot, table):
    if not isinstance(snapshot, dict) or len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        raise ValueError("工作簿无效或超过 30 MB")
    styles = snapshot.get("styles", {})
    if not isinstance(styles, dict) or len(styles) > 10000 or any(not isinstance(v, dict) for v in styles.values()):
        raise ValueError("无效或过多的工作簿样式")
    order, sheets = snapshot.get("sheetOrder"), snapshot.get("sheets")
    if not isinstance(order, list) or not 1 <= len(order) <= 12 or any(not isinstance(x, str) for x in order) or len(set(order)) != len(order) or not isinstance(sheets, dict) or set(order) != set(sheets):
        raise ValueError("工作簿最多 12 页，工作表标识不能重复")
    count, merged_count, names = 0, 0, set()
    for sid in order:
        s = sheets[sid]
        name = s.get("name") if isinstance(s, dict) else None
        if not isinstance(name, str) or not name or len(name) > 31 or re.search(r"[\\/?*\[\]:\x00-\x1f]", name) or name.lower() in names:
            raise ValueError("工作表名称无效或重复")
        names.add(name.lower())
        nr, nc = s.get("rowCount"), s.get("columnCount")
        if not isinstance(nr, int) or not isinstance(nc, int) or isinstance(nr, bool) or isinstance(nc, bool) or not 1 <= nr <= 50000 or not 1 <= nc <= 512:
            raise ValueError("工作表最多 50,000 行、512 列")
        data = s.get("cellData", {})
        if not isinstance(data, dict):
            raise ValueError("无效工作表数据")
        for r, cells in data.items():
            _index(r, nr)
            if not isinstance(cells, dict):
                raise ValueError("无效单元格数据")
            for c, cell in cells.items():
                _index(c, nc)
                count += 1
                if count > MAX_CELLS or (cell is not None and not isinstance(cell, dict)):
                    raise ValueError("最多 500,000 个单元格")
                if not cell:
                    continue
                v = _value(cell)
                if isinstance(v, str) and (len(v) > 32767 or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", v)):
                    raise ValueError("单元格文本过长或含非法控制字符")
                if isinstance(v, float) and not math.isfinite(v):
                    raise ValueError("单元格数值必须有限")
                if v is not None and not isinstance(v, (str, int, float, bool)):
                    raise ValueError("无效单元格值")
                if cell.get("si"):
                    raise ValueError("不支持未展开的共享公式")
                if cell.get("f"):
                    _formula(cell["f"])
                custom = cell.get("custom") or {}
                if not isinstance(custom, dict) or any(not isinstance(custom[k], str) for k in ("pdHeader", "pdRow", "pdColumn") if k in custom):
                    raise ValueError("单元格来源标识无效")
                raw_style = cell.get("s") or {}
                if not isinstance(raw_style, (str, dict)):
                    raise ValueError("单元格样式无效")
                _style(styles.get(raw_style, {}) if isinstance(raw_style, str) else raw_style)
        merges = s.get("mergeData") or []
        if not isinstance(merges, list) or len(merges) > 2000:
            raise ValueError("合并区域过多")
        for m in merges:
            sr, er, sc, ec = _range(m, s)
            if sr > er or sc > ec:
                raise ValueError("无效合并区域")
            merged_count += (er - sr + 1) * (ec - sc + 1)
            if merged_count > MAX_CELLS:
                raise ValueError("合并区域过大")
        for dimension, maximum in (("rowData", nr), ("columnData", nc)):
            d = s.get(dimension) or {}
            if not isinstance(d, dict):
                raise ValueError("无效行列格式")
            for k in d:
                _index(k, maximum)
    for s in sheets.values():
        if not isinstance(s.get("freeze") or {}, dict):
            raise ValueError("无效冻结设置")
    links_by_sheet = snapshot.get("pdLinks") or {}
    if not isinstance(links_by_sheet, dict):
        raise ValueError("无效链接清单")
    for sid, links in links_by_sheet.items():
        if sid not in sheets or not isinstance(links, list) or len(links) > MAX_CELLS:
            raise ValueError("无效链接清单")
        for link in links:
            if not isinstance(link, dict):
                raise ValueError("无效超链接")
            _index(link.get("row"), sheets[sid]["rowCount"])
            _index(link.get("column"), sheets[sid]["columnCount"])
            _url(link.get("url"))
    validate_source(snapshot, table)


def _color(value, default="000000"):
    value = value.get("rgb") if isinstance(value, dict) else None
    return value.lstrip("#").upper() if isinstance(value, str) and re.fullmatch(r"#?[0-9a-fA-F]{6}", value) else default


def _style(style):
    if not isinstance(style, dict) or any(not isinstance(style.get(k) or {}, dict) for k in ("bd", "n")):
        raise ValueError("无效样式结构")
    for k in ("ht", "vt", "tb", "bl", "it", "st"):
        if k in style and style[k] is not None and not isinstance(style[k], (int, bool)):
            raise ValueError("无效样式参数")
    def side(k):
        b = (style.get("bd") or {}).get(k) or {}
        if not isinstance(b, dict) or not isinstance(b.get("s", 0), int):
            raise ValueError("无效边框样式")
        return Side(style=BORDERS.get(b.get("s")), color=_color(b.get("cl")))
    fs = style.get("fs", 10)
    if not isinstance(fs, (int, float)) or isinstance(fs, bool) or not math.isfinite(fs):
        fs = 10
    font = Font(name=str(style.get("ff") or "Microsoft YaHei")[:80], size=max(6, min(72, fs)), bold=style.get("bl") == 1,
                italic=style.get("it") == 1, strike=style.get("st") == 1,
                underline="single" if style.get("ul") else None, color=_color(style.get("cl")))
    bg = style.get("bg")
    fill = PatternFill("solid", fgColor=_color(bg, "FFFFFF")) if bg else PatternFill()
    align = Alignment(horizontal={1:"left", 2:"center", 3:"right", 4:"justify"}.get(style.get("ht"), "left"),
                      vertical={1:"top", 2:"center", 3:"bottom"}.get(style.get("vt"), "center"), wrap_text=style.get("tb") == 3)
    nf = (style.get("n") or {}).get("pattern", "General")
    if not isinstance(nf, str) or len(nf) > 256:
        raise ValueError("数字格式无效")
    return font, fill, align, Border(top=side("t"), bottom=side("b"), left=side("l"), right=side("r")), nf


def _range(value, sheet):
    keys = ("startRow", "endRow", "startColumn", "endColumn")
    if not isinstance(value, dict) or any(k not in value or not isinstance(value[k], int) or isinstance(value[k], bool) for k in keys):
        raise ValueError("无效工作簿区域")
    result = tuple(_index(value[k], sheet["rowCount"] if "Row" in k else sheet["columnCount"]) for k in keys)
    sr, er, sc, ec = result
    if sr > er or sc > ec or (er-sr+1)*(ec-sc+1) > MAX_CELLS:
        raise ValueError("工作簿区域无效或过大")
    return result


def _a1(region, sheet):
    sr, er, sc, ec = _range(region, sheet)
    return "%s%d:%s%d" % (get_column_letter(sc+1), sr+1, get_column_letter(ec+1), er+1)


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("条件格式数值无效")
    return value


def _cfvo(config):
    if not isinstance(config, dict) or config.get("type") not in ("min", "max", "num", "percent", "percentile", "formula"):
        raise ValueError("条件格式阈值无效")
    kind, value = config["type"], config.get("value")
    if kind in ("min", "max"):
        value = None
    elif kind == "formula":
        if not isinstance(value, str):
            raise ValueError("条件格式公式无效")
        value = _formula(value if value.startswith("=") else "="+value)[1:]
    else:
        value = _finite(value)
    return FormatObject(type=kind, val=value)


def _conditional(config):
    if not isinstance(config, dict):
        raise ValueError("条件格式规则无效")
    data, kind = config.get("rule"), (config.get("rule") or {}).get("type") if isinstance(config.get("rule"), dict) else None
    if not isinstance(data, dict):
        raise ValueError("条件格式规则无效")
    if kind == "colorScale":
        points = data.get("config")
        if not isinstance(points, list) or not 2 <= len(points) <= 3 or any(not isinstance(x, dict) for x in points):
            raise ValueError("仅支持二色或三色色阶")
        points = sorted(points, key=lambda x:_finite(x.get("index", 0)))
        return Rule(type="colorScale", colorScale=ColorScale(cfvo=[_cfvo(x.get("value")) for x in points], color=[_color({"rgb":x.get("color")}) for x in points]))
    if kind == "dataBar":
        p = data.get("config")
        if not isinstance(p, dict):
            raise ValueError("无效数据条设置")
        return Rule(type="dataBar", dataBar=DataBar(cfvo=[_cfvo(p.get("min")),_cfvo(p.get("max"))], color=_color({"rgb":p.get("positiveColor")}), showValue=data.get("isShowValue", True)))
    if kind != "highlightCell":
        raise ValueError("此条件格式暂不能转为 XLSX，请保留 JSON 备份；支持高亮、色阶与数据条")
    style = data.get("style") or {}
    font, fill, align, border, _ = _style(style)
    dxf = DifferentialStyle(font=font if any(k in style for k in ("cl","bl","it","fs","ul","st")) else None,
                           fill=fill if style.get("bg") else None, border=border if style.get("bd") else None,
                           alignment=align if any(k in style for k in ("ht","vt","tb")) else None)
    rule = Rule(type="expression", dxf=dxf, stopIfTrue=config.get("stopIfTrue") is True)
    sub, op, value = data.get("subType"), data.get("operator"), data.get("value")
    operators = {"greaterThan":"greaterThan","greaterThanOrEqual":"greaterThanOrEqual","lessThan":"lessThan","lessThanOrEqual":"lessThanOrEqual","equal":"equal","notEqual":"notEqual","between":"between","notBetween":"notBetween"}
    if sub == "number":
        if op not in operators:
            raise ValueError("数值条件格式比较方式无效")
        values = value if op in ("between","notBetween") else [value]
        if not isinstance(values, list) or len(values) != (2 if op in ("between","notBetween") else 1):
            raise ValueError("数值条件格式阈值无效")
        rule.type="cellIs";rule.operator=op;rule.formula=[str(_finite(x)) for x in values]
    elif sub == "formula":
        rule.formula=[_formula(value if isinstance(value, str) and value.startswith("=") else "="+str(value))[1:]]
    elif sub in ("uniqueValues","duplicateValues"):
        rule.type="uniqueValues" if sub == "uniqueValues" else "duplicateValues"
    elif sub == "rank":
        rule.type="top10";rule.rank=int(_finite(value));rule.bottom=data.get("isBottom") is True;rule.percent=data.get("isPercent") is True
    elif sub == "average":
        if op not in ("greaterThan","greaterThanOrEqual","lessThan","lessThanOrEqual"):
            raise ValueError("暂不支持此平均值条件格式比较方式")
        rule.type="aboveAverage";rule.aboveAverage=op.startswith("greater");rule.equalAverage=op.endswith("OrEqual")
    elif sub == "timePeriod":
        if op not in ("today","yesterday","tomorrow","last7Days","thisMonth","lastMonth","nextMonth","thisWeek","lastWeek","nextWeek"):
            raise ValueError("日期条件格式无效")
        rule.type="timePeriod";rule.timePeriod=op
    elif sub == "text":
        # Expression anchors are replaced for each range below; quoting prevents formula injection.
        if value is not None and (not isinstance(value, str) or len(value)>4096):
            raise ValueError("文本条件格式无效")
        text='"'+str(value or "").replace('"','""')+'"'
        expressions={"containsText":"ISNUMBER(SEARCH(%s,{CELL}))"%text,"notContainsText":"ISERROR(SEARCH(%s,{CELL}))"%text,
                     "beginsWith":"LEFT({CELL},LEN(%s))=%s"%(text,text),"endsWith":"RIGHT({CELL},LEN(%s))=%s"%(text,text),
                     "equal":"{CELL}=%s"%text,"notEqual":"{CELL}<>%s"%text,"containsBlanks":"LEN(TRIM({CELL}))=0",
                     "notContainsBlanks":"LEN(TRIM({CELL}))>0","containsErrors":"ISERROR({CELL})","notContainsErrors":"NOT(ISERROR({CELL}))"}
        if op not in expressions:
            raise ValueError("文本条件格式比较方式无效")
        rule.formula=[expressions[op]]
    else:
        raise ValueError("不支持的高亮条件格式")
    return rule


def _features(ws, snapshot, sid, sheet):
    conditional = snapshot.get("pdConditional") or {}
    filters = snapshot.get("pdFilters") or {}
    if not isinstance(conditional, dict) or not isinstance(filters, dict):
        raise ValueError("无效筛选或条件格式清单")
    if set(conditional)-set(snapshot["sheets"]) or set(filters)-set(snapshot["sheets"]):
        raise ValueError("筛选或条件格式指向不存在的工作表")
    rules = conditional.get(sid) or []
    if not isinstance(rules, list) or len(rules)>500:
        raise ValueError("每页最多 500 条条件格式")
    for config in rules:
        if not isinstance(config, dict) or not isinstance(config.get("ranges"), list) or not 1<=len(config["ranges"])<=100:
            raise ValueError("条件格式区域无效")
        for region in config["ranges"]:
            rule = _conditional(config)
            address = _a1(region, sheet)
            if rule.formula:
                rule.formula=[x.replace("{CELL}",address.split(":")[0]) for x in rule.formula]
            ws.conditional_formatting.add(address,rule)
    auto = filters.get(sid)
    if auto is None:
        return
    if not isinstance(auto, dict) or not isinstance(auto.get("columns",[]), list) or not isinstance(auto.get("filteredRows",[]), list):
        raise ValueError("筛选数据无效")
    sr, er, sc, ec = _range(auto.get("range"), sheet)
    ws.auto_filter.ref = _a1(auto["range"],sheet)
    if len(auto.get("columns",[]))>sheet["columnCount"] or len(auto.get("filteredRows",[]))>sheet["rowCount"]:
        raise ValueError("筛选数据过多")
    for column in auto.get("columns",[]):
        if not isinstance(column, dict):
            raise ValueError("筛选列无效")
        cid=_index(column.get("colId"),ec-sc+1)
        item=FilterColumn(colId=cid)
        if column.get("filters") is not None:
            f=column["filters"]
            if not isinstance(f, dict) or not isinstance(f.get("filters",[]),list) or len(f.get("filters",[]))>50000 or any(not isinstance(x,str) or len(x)>32767 for x in f.get("filters",[])):
                raise ValueError("筛选值无效")
            item.filters=Filters(blank=f.get("blank") is True,filter=f.get("filters",[]))
        elif column.get("customFilters") is not None:
            f=column["customFilters"]
            if not isinstance(f,dict) or not isinstance(f.get("customFilters"),list) or not 1<=len(f["customFilters"])<=2:
                raise ValueError("自定义筛选无效")
            values=[]
            for x in f["customFilters"]:
                if not isinstance(x,dict) or x.get("operator","equal") not in operators_for_filter() or not isinstance(x.get("val"),(str,int,float)):
                    raise ValueError("自定义筛选条件无效")
                values.append(CustomFilter(operator=x.get("operator","equal"),val=str(x["val"])))
            item.customFilters=CustomFilters(_and=f.get("and")==1,customFilter=values)
        elif column.get("colorFilters") is not None:
            raise ValueError("颜色筛选暂不能转为 XLSX，请改用值筛选或保存 JSON 备份")
        ws.auto_filter.filterColumn.append(item)
    for r in auto.get("filteredRows",[]):
        idx=_index(r,sheet["rowCount"])
        if not sr<idx<=er:
            raise ValueError("筛选隐藏行超出区域")
        ws.row_dimensions[idx+1].hidden=True
    ws.sheet_properties.filterMode=bool(auto.get("filteredRows"))


def operators_for_filter():
    return {"equal","notEqual","lessThan","lessThanOrEqual","greaterThan","greaterThanOrEqual"}


def export_univer_xlsx(snapshot: Dict[str, Any], table: Dict[str, Any]) -> bytes:
    validate_snapshot(snapshot, table)
    wb = Workbook()
    wb.remove(wb.active)
    wb.calculation = CalcProperties(fullCalcOnLoad=True)
    styles, cache = snapshot.get("styles") or {}, {}
    for sid in snapshot["sheetOrder"]:
        s = snapshot["sheets"][sid]
        ws = wb.create_sheet(s["name"])
        ws.sheet_view.showGridLines = s.get("showGridlines", 1) != 0
        for r, cells in (s.get("cellData") or {}).items():
            for c, data in cells.items():
                if not data:
                    continue
                cell = ws.cell(int(r) + 1, int(c) + 1)
                cell.value = data.get("f") or _value(data)
                # A pasted '=...' string is text, only an explicit checked f is a formula.
                if not data.get("f") and isinstance(cell.value, str):
                    cell.data_type = "s"
                raw_style = data.get("s") or {}
                style = styles.get(raw_style, {}) if isinstance(raw_style, str) else raw_style
                if not isinstance(style, dict):
                    raise ValueError("单元格样式无效")
                ck = json.dumps(style, sort_keys=True)
                if ck not in cache:
                    if len(cache) > 10000:
                        raise ValueError("工作簿样式过多")
                    cache[ck] = _style(style)
                cell.font, cell.fill, cell.alignment, cell.border, cell.number_format = cache[ck]
        for r, data in (s.get("rowData") or {}).items():
            if not isinstance(data, dict):
                continue
            d = ws.row_dimensions[int(r) + 1]
            h = data.get("h")
            if isinstance(h, (int, float)) and math.isfinite(h):
                d.height = max(6, min(300, h * .75))
            d.hidden = data.get("hd") == 1
        for c, data in (s.get("columnData") or {}).items():
            if not isinstance(data, dict):
                continue
            d = ws.column_dimensions[get_column_letter(int(c) + 1)]
            width = data.get("w")
            if isinstance(width, (int, float)) and math.isfinite(width):
                d.width = max(2, min(100, (width - 5) / 7))
            d.hidden = data.get("hd") == 1
        for m in s.get("mergeData") or []:
            ws.merge_cells(start_row=m["startRow"]+1, end_row=m["endRow"]+1, start_column=m["startColumn"]+1, end_column=m["endColumn"]+1)
        f = s.get("freeze") or {}
        xs, ys = f.get("xSplit", 0), f.get("ySplit", 0)
        if isinstance(xs, int) and isinstance(ys, int) and 0 <= xs <= 512 and 0 <= ys <= 50000 and (xs or ys):
            ws.freeze_panes = get_column_letter(xs + 1) + str(ys + 1)
        for link in (snapshot.get("pdLinks") or {}).get(sid, []):
            ws.cell(link["row"]+1, link["column"]+1).hyperlink = _url(link["url"])
        if sid == SOURCE_ID:
            # Reinstate authentic links even if the client omitted its plugin resources.
            by_key = {r["key"]:r for r in table["rows"]}
            column_indices = {col["id"]: c for c, col in enumerate(table["columns"])}
            for r, cells in (s.get("cellData") or {}).items():
                for c, data in cells.items():
                    custom = (data or {}).get("custom") or {}
                    row = by_key.get(custom.get("pdRow"))
                    if row:
                        link = row["cells"][column_indices[custom["pdColumn"]]].get("link")
                        ws.cell(int(r)+1, int(c)+1).hyperlink = _url(link) if link else None
        _features(ws, snapshot, sid, s)
        if sid == SOURCE_ID:
            ws.protection.sheet = True
            ws.protection.formatCells = False
            ws.protection.formatRows = False
            ws.protection.formatColumns = False
            ws.protection.autoFilter = False
        ws.page_setup.orientation = "landscape"
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
