#!/usr/bin/env python3
"""
Локальный LAN-протокол Tuya (порт 6668) — версии 3.1 / 3.2 / 3.3 / 3.4.

Управление устройством напрямую по сети, без облака: нужны только
`device_id`, `local_key` и IP. Облако используется один раз — чтобы забрать
localKey (см. tuya_local.py --from-cloud).

Формат кадра (big-endian):

    00 00 55 AA | seq u32 | cmd u32 | len u32 | payload | crc32 u32 | 00 00 AA 55

    len = len(payload) + 8   (crc + suffix)
    crc32 считается по всему кадру от префикса до конца payload

Шифрование: AES-128-ECB, ключ = local_key (16 символов), PKCS#7.
Зависимость: pycryptodome.
"""

from __future__ import annotations

import binascii
import hashlib
import json
import os
import socket
import struct
import time
from typing import Any

try:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import pad, unpad
    HAS_CRYPTO = True
except ImportError:                     # pycryptodome не установлен
    AES = None
    pad = unpad = None
    HAS_CRYPTO = False


def _need_crypto():
    """Локальное управление без pycryptodome невозможно, но падать на импорте
    нельзя: облачный режим должен работать и без него."""
    if not HAS_CRYPTO:
        raise TuyaLocalError(
            "для управления по LAN нужен пакет pycryptodome "
            "(pip install pycryptodome) — облачный режим работает и без него"
        )

# --- константы протокола -----------------------------------------------------

PREFIX = 0x000055AA
SUFFIX = 0x0000AA55

CMD_CONTROL = 7        # уст. DP (3.1–3.3)
CMD_STATUS = 8         # ответ со статусом
CMD_DP_QUERY = 10      # запрос DP (3.1–3.3)
CMD_CONTROL_NEW = 13   # уст. DP (3.4+)
CMD_DP_QUERY_NEW = 16  # запрос DP (3.3+)
CMD_UPDATEDPS = 18

TCP_PORT = 6668
UDP_PORT_31 = 6666
UDP_PORT_33 = 6667

HEADER_FMT = ">4I"
HEADER_LEN = struct.calcsize(HEADER_FMT)
END_FMT = ">2I"
END_LEN = struct.calcsize(END_FMT)

# ответы на эти команды начинаются с 4-байтового retcode
RESPONSE_CMDS = {
    CMD_CONTROL, CMD_STATUS, CMD_DP_QUERY,
    CMD_CONTROL_NEW, CMD_DP_QUERY_NEW, CMD_UPDATEDPS,
}


class TuyaLocalError(Exception):
    pass


class TuyaDevice:
    def __init__(self, dev_id: str, address: str, local_key: str,
                 version: float = 3.3, timeout: float = 5.0):
        self.dev_id = dev_id
        self.address = address
        self.local_key = local_key.encode()
        self.version = float(version)
        self.timeout = timeout
        self.seq = 1
        if self.version >= 3.5:
            raise TuyaLocalError(
                "протокол 3.5 использует AES-GCM + HMAC и другой фрейминг; "
                "используйте tinytuya для таких устройств"
            )
        if len(self.local_key) != 16:
            raise TuyaLocalError("local_key должен быть 16 байт")

    # ---------------------------------------------------------------- crypto

    def _encrypt(self, raw: bytes) -> bytes:
        _need_crypto()
        cipher = AES.new(self.local_key, AES.MODE_ECB)
        return cipher.encrypt(pad(raw, 16))

    def _decrypt(self, raw: bytes) -> bytes:
        _need_crypto()
        cipher = AES.new(self.local_key, AES.MODE_ECB)
        data = cipher.decrypt(raw)
        try:
            return unpad(data, 16)
        except ValueError:
            # некоторые прошивки добивают нулями
            return data.rstrip(b"\x00")

    # ---------------------------------------------------------------- кадры

    def _pack(self, cmd: int, payload: bytes) -> bytes:
        length = len(payload) + END_LEN
        header = struct.pack(HEADER_FMT, PREFIX, self.seq, cmd, length)
        packet = header + payload
        crc = binascii.crc32(packet) & 0xFFFFFFFF
        packet += struct.pack(END_FMT, crc, SUFFIX)
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        return packet

    @staticmethod
    def _unpack(data: bytes):
        """Вернуть (cmd, payload, retcode) из одного кадра.

        У ответов устройств тело всегда начинается с 4-байтового retcode —
        его надо снять независимо от значения.
        """
        if len(data) < HEADER_LEN + END_LEN:
            raise TuyaLocalError("кадр короче заголовка")
        prefix, seq, cmd, length = struct.unpack_from(HEADER_FMT, data, 0)
        if prefix != PREFIX:
            raise TuyaLocalError(f"плохой префикс 0x{prefix:08x}")
        body = data[HEADER_LEN:HEADER_LEN + length - END_LEN]
        retcode = 0
        if cmd in RESPONSE_CMDS and len(body) >= 4:
            retcode = struct.unpack_from(">I", body, 0)[0]
            body = body[4:]
        return cmd, body, retcode

    def _recv_frame(self, sock: socket.socket) -> bytes:
        sock.settimeout(self.timeout)
        head = b""
        while len(head) < HEADER_LEN:
            chunk = sock.recv(HEADER_LEN - len(head))
            if not chunk:
                raise TuyaLocalError("соединение закрыто")
            head += chunk
        prefix, seq, cmd, length = struct.unpack(HEADER_FMT, head)
        if prefix != PREFIX:
            raise TuyaLocalError(f"плохой префикс 0x{prefix:08x}")
        rest = b""
        need = length
        while len(rest) < need:
            chunk = sock.recv(need - len(rest))
            if not chunk:
                break
            rest += chunk
        return head + rest

    # ---------------------------------------------------------------- шифрование полезной нагрузки

    def _encode_payload(self, cmd: int, data: dict) -> bytes:
        raw = json.dumps(data, separators=(",", ":")).encode()
        if self.version <= 3.1:
            enc = self._encrypt(raw)
            if cmd == CMD_CONTROL:
                # 3.1: контроль дополнительно подписывается md5-хвостом
                m = hashlib.md5(
                    b"data=" + enc + b"||lpv=3.1||" + self.local_key
                ).hexdigest()
                return b"3.1" + m[8:24].encode() + enc
            return enc
        if self.version >= 3.4:
            # 3.4: версия шифруется вместе с телом
            return self._encrypt(b"3.4" + 12 * b"\x00" + raw)
        # 3.2 / 3.3
        return b"3.3" + 12 * b"\x00" + self._encrypt(raw)

    def _decode_payload(self, payload: bytes) -> dict:
        if self.version >= 3.4:
            # 3.4/3.5 шифруют заголовок версии вместе с телом
            data = self._decrypt(payload)
            if data.startswith(b"3."):
                data = data[15:]
        elif self.version <= 3.1:
            data = self._decrypt(payload)
        else:
            # 3.2/3.3: заголовок версии открытый, шифруется только тело
            data = self._decrypt(payload[15:]) if payload.startswith(b"3.") else self._decrypt(payload)
        try:
            return json.loads(data.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            return {"_raw": data.hex()}

    # ---------------------------------------------------------------- команды

    def _payload_for(self, kind: str, dps: dict | None = None) -> tuple[int, dict]:
        t = str(int(time.time()))
        if self.version >= 3.4:
            if kind == "control":
                return CMD_CONTROL_NEW, {"protocol": 5, "t": int(time.time()), "data": {"dps": dps or {}}}
            return CMD_DP_QUERY_NEW, {}
        if kind == "control":
            return CMD_CONTROL, {"devId": self.dev_id, "uid": self.dev_id, "t": t, "dps": dps or {}}
        if self.version >= 3.3:
            return CMD_DP_QUERY_NEW, {"devId": self.dev_id, "uid": self.dev_id, "t": t}
        return CMD_DP_QUERY, {"gwId": self.dev_id, "devId": self.dev_id, "uid": self.dev_id, "t": t}

    def _send_receive(self, kind: str, dps: dict | None = None) -> dict:
        cmd, data = self._payload_for(kind, dps)
        packet = self._pack(cmd, self._encode_payload(cmd, data))
        host, _, port = self.address.partition(":")
        with socket.create_connection((host, int(port or TCP_PORT)), timeout=self.timeout) as sock:
            sock.sendall(packet)
            frame = self._recv_frame(sock)
        rcmd, body, retcode = self._unpack(frame)
        if retcode != 0:
            raise TuyaLocalError(f"устройство вернуло retcode={retcode}")
        return self._decode_payload(body)

    def status(self) -> dict[str, Any]:
        """Текущие значения DP: {"1": True, "2": 500, ...}"""
        res = self._send_receive("query")
        return res.get("dps", res)

    def set_dps(self, dps: dict[str, Any]) -> dict:
        """Установить DP: {"1": True, "2": 500}"""
        return self._send_receive("control", dps)

    def set_dp(self, dp: str | int, value: Any) -> dict:
        return self.set_dps({str(dp): value})

    def toggle(self, dp: str | int = "1") -> dict:
        cur = self.status()
        key = str(dp)
        return self.set_dps({key: not bool(cur.get(key))})

    def __repr__(self) -> str:
        return f"<TuyaDevice {self.dev_id} {self.address} v{self.version}>"


# --- обнаружение в сети ------------------------------------------------------
#
# Важно: старые прошивки (3.1) отвечают на широковещательный пакет по портам
# 6666/6667, а современные (3.3+) слушают ТОЛЬКО порт 7000 и ждут пакет в
# формате 6699, зашифрованный AES-GCM общим ключом md5("yGAdlopoPVldABfn").
# Если слать только «старый» пакет — на обычной квартире не найдётся ничего.

UDP_KEY = hashlib.md5(b"yGAdlopoPVldABfn").digest()
PREFIX_6699 = 0x00006699
SUFFIX_6699 = 0x00009966
CMD_REQ_DEVINFO = 0x25     # «кто здесь» для 3.3+/3.5
UDP_PORT_INFO = 7000


def _local_ipv4() -> list[str]:
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:  # маршрут по умолчанию
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return [ip for ip in ips if not ip.startswith("127.")]


def _pack_6699(cmd: int, payload: bytes, seq: int = 1) -> bytes:
    """Кадр 6699: заголовок 18 Б + IV(12) + AES-GCM + tag(16) + суффикс."""
    _need_crypto()
    header = struct.pack(">IHIII", PREFIX_6699, 0, seq, cmd, len(payload) + 28)
    cipher = AES.new(UDP_KEY, AES.MODE_GCM, nonce=os.urandom(12))
    cipher.update(header[4:])
    ct, tag = cipher.encrypt_and_digest(payload)
    return header + cipher.nonce + ct + tag + struct.pack(">I", SUFFIX_6699)


def _parse_6699(data: bytes) -> bytes:
    _need_crypto()
    prefix, _unk, _seq, _cmd, length = struct.unpack_from(">IHIII", data, 0)
    body = data[18:18 + length]
    iv, ct, tag = body[:12], body[12:-16], body[-16:]
    cipher = AES.new(UDP_KEY, AES.MODE_GCM, nonce=iv)
    cipher.update(data[4:18])
    return cipher.decrypt_and_verify(ct, tag)


def _json_from_bytes(raw: bytes) -> dict:
    text = raw.decode("utf-8", "replace")
    start = text.find("{")
    if start < 0:
        return {}
    try:
        return json.loads(text[start:])
    except json.JSONDecodeError:
        return {}


def _collect(sock: socket.socket, deadline: float, found: dict) -> None:
    while time.time() < deadline:
        try:
            sock.settimeout(max(0.2, deadline - time.time()))
            data, addr = sock.recvfrom(4096)
        except (socket.timeout, OSError):
            break
        try:
            if data[:4] == b"\x00\x00\x66\x99":
                info = _json_from_bytes(_parse_6699(data))
            else:
                _p, _s, _c, length = struct.unpack_from(HEADER_FMT, data, 0)
                body = data[HEADER_LEN:HEADER_LEN + length - END_LEN]
                info = _json_from_bytes(body) or _json_from_bytes(body[4:])
        except Exception:  # noqa: BLE001
            continue
        dev_id = info.get("gwId") or info.get("devId")
        if dev_id:
            found[dev_id] = {
                "id": dev_id,
                "ip": addr[0],
                "version": str(info.get("version", "") or ""),
                "product_key": info.get("productKey", "") or info.get("product_key", ""),
            }


def _discover_builtin(timeout: float) -> list[dict]:
    """Свой поиск: 6699/7000 для новых + 55AA/6666-6667 для старых."""
    found: dict[str, dict] = {}
    my_ips = _local_ipv4()
    payload = json.dumps({"from": "app", "ip": my_ips[0] if my_ips else "0.0.0.0"}).encode()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        packet = _pack_6699(CMD_REQ_DEVINFO, payload)
        targets = {".".join(ip.split(".")[:3]) + ".255" for ip in my_ips}
        targets.add("255.255.255.255")
        for host in targets:
            try:
                sock.sendto(packet, (host, UDP_PORT_INFO))
            except OSError:
                pass
        _collect(sock, time.time() + timeout * 0.7, found)
    finally:
        sock.close()

    # добить старые 3.1 тем же сокетом на 6666/6667
    for port in (UDP_PORT_31, UDP_PORT_33):
        s2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s2.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            legacy = (b"\x00\x00U\xaa\x00\x00\x00\x00\x00\x00\x00\x0a"
                      + struct.pack(">I", 8 + len(payload)) + payload
                      + b"\x00\x00\xaaU")
            s2.sendto(legacy, ("255.255.255.255", port))
            _collect(s2, time.time() + timeout * 0.15, found)
        except OSError:
            pass
        finally:
            s2.close()

    return list(found.values())


def discover(timeout: float = 8.0) -> list[dict]:
    """Поиск Tuya-устройств в локальной сети.

    Основной путь — tinytuya.deviceScan: он умеет все версии прошивок и
    перебирает интерфейсы. Если библиотеки нет — работает встроенный поиск.

    Внимание: в tinytuya 1.21 у deviceScan второй аргумент — это maxretry,
    а длительность ожидания задаётся модульной константой SCANTIME.
    """
    try:
        import tinytuya  # noqa: PLC0415

        tinytuya.SCANTIME = float(timeout)
        raw = tinytuya.deviceScan(False, poll=False)
        out = []
        for ip, info in raw.items():
            dev_id = info.get("gwId") or info.get("devId")
            if dev_id:
                out.append({
                    "id": dev_id,
                    "ip": ip,
                    "version": str(info.get("version", "") or ""),
                    "product_key": info.get("productKey", "") or "",
                })
        if out:
            return out
    except Exception:  # noqa: BLE001
        pass
    return _discover_builtin(timeout)



if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Tuya LAN client")
    ap.add_argument("--discover", action="store_true", help="найти устройства в сети")
    ap.add_argument("--id", help="device id")
    ap.add_argument("--ip", help="IP устройства")
    ap.add_argument("--key", help="local_key")
    ap.add_argument("--version", default="3.3")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--set", help='DP в виде "1=true" или "2=500"')
    args = ap.parse_args()

    if args.discover:
        for d in discover():
            print(f"  {d['id']:24} {d['ip']:16} v{d['version']}  pk={d['product_key']}")
        raise SystemExit(0)

    if not (args.id and args.ip and args.key):
        ap.print_help()
        raise SystemExit(2)

    dev = TuyaDevice(args.id, args.ip, args.key, float(args.version))
    if args.status or not args.set:
        print(json.dumps(dev.status(), indent=2, ensure_ascii=False))
    if args.set:
        k, _, v = args.set.partition("=")
        val: Any = v
        if v.lower() in ("true", "false"):
            val = v.lower() == "true"
        elif v.lstrip("-").isdigit():
            val = int(v)
        print(json.dumps(dev.set_dps({k: val}), indent=2, ensure_ascii=False))
