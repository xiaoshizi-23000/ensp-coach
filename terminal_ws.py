import base64
import hashlib
import json
import socket
import struct
import threading

import studio
from ensp_kit import Vrp, device_lock
from vrp_security import clean_command

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_FRAME = 64 * 1024
MAX_MESSAGE = 64 * 1024
MAX_OUTPUT = 512 * 1024
MAX_SESSIONS = 8
ACTIVE_PORTS = set()
ACTIVE_LOCK = threading.Lock()


class WebSocketClosed(Exception):
    pass


class FrameError(Exception):
    def __init__(self, message, code=1002):
        super().__init__(message)
        self.code = code


def _reject(handler, status, extra_headers=None):
    handler.send_response(status)
    handler.send_header("Content-Length", "0")
    handler.send_header("Connection", "close")
    for key, value in (extra_headers or {}).items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.close_connection = True
    raise WebSocketClosed()


def handshake(handler):
    headers = handler.headers
    if (headers.get("Upgrade") or "").lower() != "websocket":
        _reject(handler, 400)
    connection = (headers.get("Connection") or "").lower()
    if "upgrade" not in [part.strip() for part in connection.split(",")]:
        _reject(handler, 400)
    version = (headers.get("Sec-WebSocket-Version") or "").strip()
    if version != "13":
        _reject(handler, 426, {"Sec-WebSocket-Version": "13"})
    key = (headers.get("Sec-WebSocket-Key") or "").strip()
    try:
        if len(base64.b64decode(key, validate=True)) != 16:
            raise ValueError
    except Exception:
        _reject(handler, 400)
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")
    handler.send_response(101, "Switching Protocols")
    handler.send_header("Upgrade", "websocket")
    handler.send_header("Connection", "Upgrade")
    handler.send_header("Sec-WebSocket-Accept", accept)
    handler.end_headers()
    handler.wfile.flush()


def _read_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise WebSocketClosed()
        data.extend(chunk)
    return bytes(data)


def recv_frame(sock):
    first, second = _read_exact(sock, 2)
    fin = bool(first & 0x80)
    if first & 0x70:
        raise FrameError("RSV 位必须为 0")
    opcode = first & 0x0F
    if opcode not in (0, 1, 2, 8, 9, 10):
        raise FrameError("不支持的 WebSocket opcode")
    masked = bool(second & 0x80)
    length = second & 0x7F
    if length == 126:
        length = struct.unpack("!H", _read_exact(sock, 2))[0]
        if length < 126:
            raise FrameError("非最短长度编码")
    elif length == 127:
        length = struct.unpack("!Q", _read_exact(sock, 8))[0]
        if length < 65536:
            raise FrameError("非最短长度编码")
    if opcode >= 8 and (not fin or length > 125):
        raise FrameError("控制帧不能分片且长度不能超过 125")
    if not masked:
        raise FrameError("客户端帧必须使用掩码")
    if length > MAX_FRAME:
        raise FrameError("WebSocket 帧过大", 1009)
    mask = _read_exact(sock, 4)
    payload = bytearray(_read_exact(sock, length))
    for i in range(length):
        payload[i] ^= mask[i % 4]
    return fin, opcode, bytes(payload)


def send_frame(sock, opcode, payload=b""):
    if opcode >= 8 and len(payload) > 125:
        raise ValueError("控制帧负载过长")
    length = len(payload)
    if length < 126:
        header = bytes((0x80 | opcode, length))
    elif length < 65536:
        header = bytes((0x80 | opcode, 126)) + struct.pack("!H", length)
    else:
        header = bytes((0x80 | opcode, 127)) + struct.pack("!Q", length)
    sock.sendall(header + payload)


def send_json(sock, obj):
    send_frame(sock, 1, json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _close(sock, code=1000, reason=""):
    payload = struct.pack("!H", code) + reason.encode("utf-8")[:123]
    try:
        send_frame(sock, 8, payload)
    except OSError:
        pass


def _acquire_session(port):
    with ACTIVE_LOCK:
        if len(ACTIVE_PORTS) >= MAX_SESSIONS or port in ACTIVE_PORTS:
            return False
        ACTIVE_PORTS.add(port)
        return True


def _release_session(port):
    with ACTIVE_LOCK:
        ACTIVE_PORTS.discard(port)


def is_active(port):
    with ACTIVE_LOCK:
        return port in ACTIVE_PORTS


def _decode_message(opcode, payload):
    if opcode != 1:
        raise FrameError("只支持文本消息", 1003)
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FrameError("WebSocket 文本不是合法 UTF-8", 1007) from exc
    try:
        message = json.loads(text)
    except json.JSONDecodeError:
        return None
    return message if isinstance(message, dict) else None


def serve(handler, port, lab_id, device):
    try:
        handshake(handler)
    except WebSocketClosed:
        return
    sock = handler.connection
    handler.close_connection = True
    sock.settimeout(1800)
    if not _acquire_session(port):
        try:
            send_json(sock, {"type": "error", "message": "同一设备已有终端连接，或终端数量已达上限"})
            _close(sock, 1013)
        except OSError:
            pass
        return
    client = None
    try:
        with device_lock(port):
            client = Vrp("127.0.0.1", port, timeout=25)
            banner = client.open()
            client.cmd("screen-length 0 temporary", 6)
        send_json(sock, {"type": "ready", "device": device, "lab": lab_id,
                         "output": studio.strip_terminal(banner)})
        fragment_opcode = None
        fragment = bytearray()
        while True:
            fin, opcode, payload = recv_frame(sock)
            if opcode == 8:
                _close(sock)
                break
            if opcode == 9:
                send_frame(sock, 10, payload)
                continue
            if opcode == 10:
                continue
            if opcode in (1, 2):
                if fragment_opcode is not None:
                    raise FrameError("上一条分片消息尚未结束")
                if opcode == 2:
                    raise FrameError("只支持文本消息", 1003)
                if fin:
                    message = _decode_message(opcode, payload)
                else:
                    fragment_opcode = opcode
                    fragment = bytearray(payload)
                    if len(fragment) > MAX_MESSAGE:
                        raise FrameError("WebSocket 消息过大", 1009)
                    continue
            elif opcode == 0:
                if fragment_opcode is None:
                    raise FrameError("收到无起始帧的 continuation")
                fragment.extend(payload)
                if len(fragment) > MAX_MESSAGE:
                    raise FrameError("WebSocket 消息过大", 1009)
                if not fin:
                    continue
                message = _decode_message(fragment_opcode, bytes(fragment))
                fragment_opcode = None
                fragment = bytearray()
            else:
                continue
            if message is None:
                send_json(sock, {"type": "error", "message": "终端消息必须是 JSON 对象"})
                continue
            kind = message.get("type")
            if kind == "ping":
                send_json(sock, {"type": "pong"})
                continue
            if kind != "command":
                continue
            command = message.get("command")
            if not isinstance(command, str) or not command.strip():
                send_json(sock, {"type": "error", "message": "命令必须是非空字符串"})
                continue
            try:
                command = clean_command(command.strip())
            except ValueError as exc:
                send_json(sock, {"type": "error", "message": str(exc)})
                continue
            try:
                with device_lock(port):
                    output = client.cmd(command, timeout=60)
            except Exception as exc:
                send_json(sock, {"type": "error", "message": f"设备连接失败：{exc}"})
                _close(sock, 1011)
                break
            output = studio.strip_terminal(output)
            if len(output) > MAX_OUTPUT:
                output = output[:MAX_OUTPUT] + "\n[输出超过 512KB，已截断]"
            send_json(sock, {"type": "output", "command": command, "output": output})
    except FrameError as exc:
        try:
            send_json(sock, {"type": "error", "message": str(exc)})
            _close(sock, exc.code)
        except OSError:
            pass
    except (WebSocketClosed, BrokenPipeError, ConnectionResetError, socket.timeout):
        pass
    except OSError:
        pass
    except Exception as exc:
        try:
            send_json(sock, {"type": "error", "message": str(exc)})
            _close(sock, 1011)
        except OSError:
            pass
    finally:
        if client:
            client.close()
        _release_session(port)
