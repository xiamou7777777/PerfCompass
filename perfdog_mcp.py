# -*- coding: utf-8 -*-
"""PerfDog MCP 客户端（streamable HTTP 传输），只依赖 requests。

【为什么不用官方 MCP SDK】
    本工具只需要「初始化 → 调工具」两件事，MCP 协议本身就是 JSON-RPC 2.0，
    手写 200 行比拖一个 SDK 更好打包（PyInstaller 也更省事）。

【协议要点】
    1. POST JSON-RPC 到 https://perfdog.qq.com/mcp，请求头带 Mcp_token。
    2. initialize 之后服务器可能返回 Mcp-Session-Id，后续请求要带上。
    3. 响应可能是 application/json，也可能是 text/event-stream（SSE）：
       SSE 里每一行 "data: {json}" 是一条消息，取 id 匹配的那条。
    4. 通知类请求（notifications/initialized）服务器返回 202 且没有 body。

【踩过的两个坑】
    · 服务器返回的 SSE 没有声明 charset，requests 会按 ISO-8859-1 解码，
      把中文和部分 UTF-8 字节解坏；必须自己用 resp.content.decode("utf-8")。
    · Python 的 str.splitlines() 会在 U+0085、U+2028 等字符处断行，
      而 UTF-8 中文里恰好可能出现这些字节被误解码出来的字符，
      导致 JSON 被截断解析失败。所以只按 "\\n" 切。
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import sys
import time
from typing import Any, Dict, Iterable, Optional

import requests

DEFAULT_URL = "https://perfdog.qq.com/mcp"
CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".dsh", "storages", "mcp_connector.json")
MAX_MCP_IMAGE_BYTES = 1024 * 1024


class McpError(RuntimeError):
    """网络 / JSON-RPC 层面的错误（连不上、协议错误等）。"""


class McpToolError(RuntimeError):
    """工具调用返回 success=false（报告不存在、无权限等业务错误）。"""


class McpAuthError(McpError):
    """token 无效或过期；上层据此返回 401，让用户重新填写。"""


def _inline_images(content):
    """仅接收有限的 MCP 内联位图，不自动打开放大、外链或 SVG。"""
    images = []
    for item in content:
        if not isinstance(item, dict) or item.get('type') != 'image':
            continue
        mime = item.get('mimeType')
        encoded = item.get('data')
        if not isinstance(encoded, str) or len(encoded) > ((MAX_MCP_IMAGE_BYTES + 2) // 3) * 4:
            continue
        if mime not in ('image/png', 'image/jpeg', 'image/webp'):
            continue
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            continue
        if len(data) > MAX_MCP_IMAGE_BYTES:
            continue
        valid = ((mime == 'image/png' and data.startswith(b'\x89PNG\r\n\x1a\n'))
                 or (mime == 'image/jpeg' and data.startswith(b'\xff\xd8\xff'))
                 or (mime == 'image/webp' and data[:4] == b'RIFF' and data[8:12] == b'WEBP'))
        if valid:
            images.append({'mimeType': mime, 'data': encoded})
            if len(images) == 5:
                break
    return images


def load_connection(config_path: str = CONFIG_PATH) -> Dict[str, Any]:
    """从本机 DSH 的连接配置里读出 PerfDog MCP 的地址和请求头（含 token）。

    仅命令行模式使用；Web 模式显式传 use_local_config=False，绝不读这个文件，
    否则会出现「谁登录都用部署机器账号」的越权问题。

    找不到配置时退回公开地址 + 空请求头（后续调用会因为缺 token 报错，提示用户提供）。
    """
    try:
        with open(config_path, "r", encoding="utf-8-sig") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        return {"url": DEFAULT_URL, "headers": {}}

    tables = cfg.get("tables") or {}
    connections = tables.get("connections") or {}
    for conn in connections.values():
        if not isinstance(conn, dict):
            continue
        url = conn.get("url") or ""
        if "perfdog" in url and conn.get("transport") in ("streamable-http", "sse"):
            headers = dict(conn.get("headers") or {})
            headers.setdefault("Accept", "application/json, text/event-stream")
            return {"url": url, "headers": headers}
    return {"url": DEFAULT_URL, "headers": {}}


class McpClient:
    def __init__(
        self,
        url: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
        token: Optional[str] = None,
        timeout: float = 120.0,
        verbose: bool = False,
        use_local_config: bool = True,
    ) -> None:
        # Web 多用户模式必须 use_local_config=False，绝不能借用本机 DSH 的 token。
        conn = load_connection() if use_local_config else {
            "url": DEFAULT_URL,
            "headers": {"Accept": "application/json, text/event-stream"},
        }
        self.url = url or conn["url"]
        self.headers = dict(conn["headers"])
        if headers:
            self.headers.update(headers)
        if token:
            self.headers["Mcp_token"] = token
        elif use_local_config and os.environ.get("PERFDOG_MCP_TOKEN") and "Mcp_token" not in self.headers:
            self.headers["Mcp_token"] = os.environ["PERFDOG_MCP_TOKEN"]
        self.timeout = timeout
        self.verbose = verbose
        self.session_id: Optional[str] = None
        self.protocol_version: Optional[str] = None
        self._next_id = 1
        self._http = requests.Session()

    # -- transport ---------------------------------------------------------
    def _log(self, msg: str) -> None:
        if self.verbose:
            print("[mcp] " + msg, file=sys.stderr)

    def _post(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """发一条 JSON-RPC 消息，返回解析后的消息体（通知类请求返回 None）。"""
        headers = dict(self.headers)
        headers["Content-Type"] = "application/json"
        # 服务器如果在 initialize 时下发了会话 ID，后续请求都要带
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        resp = self._http.post(self.url, headers=headers, json=payload, timeout=self.timeout)
        sid = resp.headers.get("Mcp-Session-Id")
        if sid:
            self.session_id = sid

        if resp.status_code in (401, 403):
            raise McpAuthError("PerfDog token 无效或已过期 (HTTP %s)" % resp.status_code)
        if resp.status_code >= 400:
            raise McpError(
                "HTTP %s from %s: %s" % (resp.status_code, self.url, (resp.text or "")[:500])
            )

        ctype = (resp.headers.get("Content-Type") or "").lower()
        # 服务器发的是 UTF-8 但没有 charset 声明，requests 会按 ISO-8859-1 解码把中文弄乱，
        # 所以这里用原始字节自己解码；utf-8-sig 顺便吃掉可能存在的 BOM。
        body = resp.content.decode("utf-8-sig", errors="replace")
        if "id" not in payload or not body.strip():
            return None                      # 通知不消费响应体
        if "text/event-stream" in ctype or body.lstrip().startswith("event:"):
            return self._last_sse_json(body, payload.get("id"))
        if "\ndata:" in body or body.lstrip().startswith("data:"):
            # 有些代理会把 SSE 的 Content-Type 改掉，只能靠内容判断
            return self._last_sse_json(body, payload.get("id"))
        try:
            msg = json.loads(body)
        except ValueError:
            raise McpError("Unexpected non-JSON response: %r" % body[:500])
        if not isinstance(msg, dict):
            raise McpError("Expected a JSON-RPC response object")
        return msg

    @staticmethod
    def _last_sse_json(body: str, req_id: Any) -> Optional[Dict[str, Any]]:
        """从 SSE 文本里挑出属于本次请求的那条 JSON-RPC 响应。

        只按 "\\n" 切行（不能用 splitlines，原因见模块说明）。
        精确匹配 id；只为旧服务兼容没有 id 的唯一结果，且不能混有其他响应。
        """
        exact = None
        legacy = None
        response_count = 0
        for raw in body.split("\n"):
            raw = raw.rstrip("\r")
            if not raw.startswith("data:"):
                continue
            data = raw[5:].strip()
            if not data or data == "[DONE]":
                continue
            try:
                msg = json.loads(data)
            except ValueError:
                continue
            if not isinstance(msg, dict) or ("result" not in msg and "error" not in msg):
                continue
            response_count += 1
            msg_id = msg.get("id")
            if type(msg_id) is type(req_id) and msg_id == req_id:
                exact = msg
            elif msg_id is None and "result" in msg and "error" not in msg:
                legacy = msg
        if exact is not None:
            return exact
        return legacy if response_count == 1 else None

    def _rpc(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        msg = self._post(payload)
        if msg is None:
            raise McpError("No matching response for %s" % method)
        msg_id = msg.get("id")
        if msg_id is not None and (type(msg_id) is not type(req_id) or msg_id != req_id):
            raise McpError("Mismatched response ID for %s" % method)
        if "error" in msg and msg["error"]:
            err = msg["error"]
            raise McpError("%s failed: %s (%s)" % (method, err.get("message"), err.get("code")))
        return msg.get("result") or {}

    def _notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._post(payload)

    # -- protocol ----------------------------------------------------------
    def initialize(self) -> Dict[str, Any]:
        """握手。按新→旧依次尝试协议版本，哪个版本被接受就用哪个。

        服务器目前支持 2025-06-18；留 2024-11-05 等旧版本是为了服务器升级/
        回滚时脚本不至于直接不能用。
        """
        last_err: Optional[Exception] = None
        for version in ("2025-06-18", "2025-03-26", "2024-11-05"):
            try:
                result = self._rpc(
                    "initialize",
                    {
                        "protocolVersion": version,
                        "capabilities": {},
                        "clientInfo": {"name": "perfdog-xlsx", "version": "1.0.0"},
                    },
                )
                self.protocol_version = result.get("protocolVersion") or version
                self._notify("notifications/initialized")
                self._log("initialized, protocol=%s session=%s" % (self.protocol_version, self.session_id))
                return result
            except McpAuthError:
                raise                       # 保留401语义，失效token不尝试其它协议
            except McpError as exc:
                last_err = exc
                self.session_id = None
                continue
        raise McpError("MCP initialize failed: %s" % last_err)

    def list_tools(self) -> Iterable[Dict[str, Any]]:
        result = self._rpc("tools/list", {})
        return result.get("tools") or []

    def call_tool(self, name: str, arguments: Dict[str, Any], *, include_image_content: bool = False) -> Dict[str, Any]:
        """调用一个 MCP 工具，并把它返回的内容解析成 Python 对象。

        PerfDog 的工具结果通常长这样：
            {"content":[{"type":"text","text":"{\"success\":true,...}"}]}
        也就是「文本里包着一段 JSON」，这里统一拆开返回 dict；
        如果文本不是 JSON（例如返回的是 TOON 表格），则原样放在 {"_text": ...} 里
        （实际上 get_report_data / list_labels 返回的是 {"data": "TOON文本"} 这样的 JSON）。
        时序工具显式启用 include_image_content 时，另在 _mcp_images 里附带有限的内联位图。
        """
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            texts = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
            raise McpToolError("%s: %s" % (name, " ".join(texts)[:800]))
        content = result.get("content") or []
        if result.get("structuredContent") is not None:
            parsed = result["structuredContent"]
        else:
            parts = [item.get("text", "") for item in content if item.get("type") == "text"]
            text = "\n".join(parts).strip()
            if not text:
                parsed = {}
            else:
                try:
                    parsed = json.loads(text)
                except ValueError:
                    parsed = {"_text": text}
        images = _inline_images(content) if include_image_content else []
        if images:
            return {**(parsed if isinstance(parsed, dict) else {'data': parsed}), '_mcp_images': images}
        return parsed

    # -- convenience -------------------------------------------------------
    def call(self, name: str, **arguments: Any) -> Dict[str, Any]:
        """call_tool 的关键字参数版：client.call("perfdog_list_labels", report_id=...)。"""
        return self.call_tool(name, arguments)

    def close(self) -> None:
        """释放连接池。并发抓取时每个线程都要自己 close，否则连接会堆积。"""
        try:
            self._http.close()
        except Exception:
            pass


def _probe(report_id: Optional[str] = None) -> None:
    """检查已配置连接的工具列表；仅当操作者提供有权访问的报告 ID 时读取指标。"""
    client = McpClient()
    try:
        client.initialize()
        tools = list(client.list_tools())
        print("tools:", len(tools))
        print("names:", ", ".join(t.get("name", "?") for t in tools))
        if report_id:
            out = client.call("perfdog_get_metrics", report_id=report_id)
            print("get_metrics keys:", list(out)[:6], "count:", out.get("count"))
    finally:
        client.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="PerfDog MCP 连接自检；不指定选项时仅显示帮助，不联网。")
    parser.add_argument("--check", action="store_true", help="使用本机已有授权检查连接并列出工具")
    parser.add_argument("--report-id", help="另行检查自己有权访问的指定报告，需要联网")
    args = parser.parse_args()
    if args.check or args.report_id:
        _probe(args.report_id)
    else:
        parser.print_help()
