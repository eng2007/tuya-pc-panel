#!/usr/bin/env python3
"""
Tuya IoT Cloud (openapi) client — официальный API платформы Tuya.

Даёт то, чего не даёт LAN-протокол: список устройств, localKey, спецификации
DP (чтобы рисовать правильные контролы) и сцены (они живут только в облаке).

Нужен бесплатный аккаунт developer.tuya.com и привязанный к проекту аккаунт
Smart Life (QR-код). См. docs/REPORT.md, раздел «Что работает: официальный Cloud API».

Зависимостей нет — только stdlib.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

# Хосты по регионам. Регион проекта задаётся при создании проекта в консоли
# разработчика и должен совпадать с регионом аккаунта Smart Life.
HOSTS = {
    "eu": "https://openapi.tuyaeu.com",      # Europe
    "us": "https://openapi.tuyaus.com",      # Western America
    "az": "https://openapi.tuyaus.com",      # Americas (alias)
    "cn": "https://openapi.tuyacn.com",      # China
    "in": "https://openapi.tuyain.com",      # India
    "sg": "https://openapi-ap-southeast-1.tuyaeu.com",
}


class TuyaCloudError(Exception):
    def __init__(self, code, msg, payload=None):
        super().__init__(f"{code}: {msg}")
        # Tuya возвращает код то числом, то строкой — приводим к строке,
        # иначе сравнения вида code == "28841106" не срабатывают
        self.code = str(code)
        self.msg = msg
        self.payload = payload


class TuyaCloud:
    """Минимальный клиент openapi: token + подпись + нужные ручки."""

    def __init__(self, access_id: str, access_secret: str, region: str = "eu", timeout: int = 25):
        region = (region or "eu").lower()
        if region not in HOSTS:
            raise ValueError(f"unknown region {region!r}, expected one of {sorted(HOSTS)}")
        self.access_id = access_id.strip()
        self.access_secret = access_secret.strip()
        self.region = region
        self.host = HOSTS[region]
        self.timeout = timeout
        self.token: str | None = None
        self.token_expire = 0.0
        self.uid: str | None = None

    # ---------------------------------------------------------------- подпись

    def _hmac(self, msg: str) -> str:
        return hmac.new(
            self.access_secret.encode(), msg.encode(), hashlib.sha256
        ).hexdigest().upper()

    def _sign(self, method: str, path: str, body: str, token: str, t: str, nonce: str) -> str:
        """sign = HMAC-SHA256(client_id + access_token + t + nonce + stringToSign, secret).

        stringToSign = METHOD \\n sha256(body) \\n\\n path_with_query
        """
        content_hash = hashlib.sha256(body.encode()).hexdigest()
        string_to_sign = f"{method}\n{content_hash}\n\n{path}"
        return self._hmac(f"{self.access_id}{token}{t}{nonce}{string_to_sign}")

    # ---------------------------------------------------------------- запросы

    def _raw(self, method: str, path: str, body: str = "", token: str = "") -> dict:
        t = str(int(time.time() * 1000))
        nonce = uuid.uuid4().hex[:16] if token else ""
        headers = {
            "client_id": self.access_id,
            "t": t,
            "sign_method": "HMAC-SHA256",
            "sign": self._sign(method, path, body, token, t, nonce),
            "Content-Type": "application/json",
            "lang": "en",
        }
        if token:
            headers["access_token"] = token
            headers["nonce"] = nonce

        req = urllib.request.Request(
            self.host + path,
            data=body.encode() if body else None,
            method=method,
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            raise TuyaCloudError(f"HTTP{e.code}", raw[:400]) from None
        except Exception as e:  # noqa: BLE001
            raise TuyaCloudError("NETWORK", repr(e)) from None

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise TuyaCloudError("BAD_JSON", raw[:400]) from None

        if not data.get("success", False):
            raise TuyaCloudError(data.get("code", "?"), data.get("msg", ""), data)
        return data

    # ---------------------------------------------------------------- токен

    def connect(self) -> str:
        path = "/v1.0/token?grant_type=1"
        data = self._raw("GET", path)
        res = data["result"]
        self.token = res["access_token"]
        self.token_expire = time.time() + int(res.get("expire_time", 7200)) - 60
        self.uid = res.get("uid")
        return self.token

    def _ensure_token(self):
        if not self.token or time.time() > self.token_expire:
            self.connect()

    def request(self, method: str, path: str, body: dict | None = None,
                query: dict | None = None) -> dict:
        self._ensure_token()
        if query:
            path = path + "?" + urllib.parse.urlencode(query)
        payload = json.dumps(body, separators=(",", ":")) if body is not None else ""
        try:
            return self._raw(method, path, payload, self.token or "")["result"]
        except TuyaCloudError as e:
            # токен мог истечь на стороне сервера — один раз переавторизуемся
            if e.code in ("1010", "1011", "PERMISSION_DENIED", "TOKEN_INVALID"):
                self.connect()
                return self._raw(method, path, payload, self.token or "")["result"]
            raise

    # ---------------------------------------------------------------- данные

    def devices(self) -> list[dict]:
        """Все устройства аккаунта, включая local_key и category."""
        out, size = [], 50
        while True:
            res = self.request("GET", "/v1.0/iot-01/associated-users/devices", query={"size": size})
            batch = res.get("devices", [])
            out.extend(batch)
            if not res.get("has_more") or not batch:
                break
        return out

    def device(self, dev_id: str) -> dict:
        return self.request("GET", f"/v1.0/devices/{dev_id}")

    def specifications(self, dev_id: str) -> dict:
        """Функции/статусы DP — по ним строятся контролы в UI.

        Важно: `dp_id` отдаёт только версия **v1.1**. В v1.0 есть лишь `code`,
        а без `dp_id` не собрать ни LAN-команду, ни показания датчика.
        """
        return self.request("GET", f"/v1.1/devices/{dev_id}/specifications")

    def status(self, dev_id: str) -> list[dict]:
        return self.request("GET", f"/v1.0/devices/{dev_id}/status")

    def commands(self, dev_id: str, commands: list[dict]) -> dict:
        """commands: [{"code": "switch_1", "value": true}, ...]"""
        return self.request("POST", f"/v1.0/devices/{dev_id}/commands", body={"commands": commands})

    # ---------------------------------------------------------------- сцены

    def scenes(self) -> list[dict]:
        """Ручные сцены («Tap-to-Run») аккаунта.

        Требует подписки проекта на Scene API, иначе сервер вернёт
        28841106 «This API is not subscribed».
        """
        out = []
        page = 1
        while True:
            res = self.request(
                "GET", "/v1.0/iot-03/scenes",
                query={"page_no": page, "page_size": 50},
            )
            batch = res.get("list", []) or []
            out.extend(batch)
            if len(batch) < 50:
                break
            page += 1
        return out

    def automations(self) -> list[dict]:
        """Автоматизации (по времени/погоде/событию) — тоже Scene API."""
        out = []
        page = 1
        while True:
            res = self.request(
                "GET", "/v1.0/iot-03/automations",
                query={"page_no": page, "page_size": 50},
            )
            batch = res.get("list", []) or []
            out.extend(batch)
            if len(batch) < 50:
                break
            page += 1
        return out

    def scenes_legacy(self) -> list[dict]:
        """Сцены через устаревший Scene Linkage (iot-02).

        Этот сервис в консоли помечен [deprecated] и отдаёт только сцены
        старого формата. Современные «Tap-to-Run» живут в iot-03, поэтому
        здесь обычно пусто — но ручка полезна для диагностики.
        """
        res = self.request("GET", "/v1.0/iot-02/scenes",
                           query={"page_no": 1, "page_size": 50})
        out = []
        for s in (res.get("data") or res.get("list") or []):
            out.append({
                "scene_id": s.get("id") or s.get("sceneId") or s.get("scene_id"),
                "name": s.get("name") or s.get("sceneName") or "",
                "_legacy": True,
            })
        return out

    def trigger_scene(self, scene_id: str, legacy: bool = False) -> dict:
        base = "/v1.0/iot-02/scenes" if legacy else "/v1.0/iot-03/scenes"
        return self.request("POST", f"{base}/{scene_id}/trigger", body={})

    # ---------------------------------------------------------------- прочее

    def homes(self) -> list[dict]:
        res = self.request("GET", "/v1.0/users/%s/homes" % (self.uid or ""))
        return res if isinstance(res, list) else res.get("list", [])


if __name__ == "__main__":
    import os
    import sys

    aid = os.environ.get("TUYA_ACCESS_ID") or (sys.argv[1] if len(sys.argv) > 1 else "")
    asec = os.environ.get("TUYA_ACCESS_SECRET") or (sys.argv[2] if len(sys.argv) > 2 else "")
    reg = os.environ.get("TUYA_REGION", "eu")
    if not aid or not asec:
        print("usage: TUYA_ACCESS_ID=... TUYA_ACCESS_SECRET=... python tuya_cloud.py")
        raise SystemExit(2)

    api = TuyaCloud(aid, asec, reg)
    api.connect()
    print(f"token ok, uid={api.uid}")
    for d in api.devices():
        print(f"  {d.get('name','?'):30} {d['id']}  {d.get('category','?'):16} "
              f"key={'yes' if d.get('local_key') else 'no':3} online={d.get('online')}")
    for s in api.scenes():
        print(f"  scene: {s.get('name','?'):30} {s.get('scene_id')}")
