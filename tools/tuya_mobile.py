#!/usr/bin/env python3
"""
Мобильный API SmartLife (a1-*.lifeaiot.com/api.json) — разведка и каркас.

Здесь собрано ВСЁ, что удалось восстановить из APK:

  * хост по региону            — assets/thing_domains_v1/regions (AES-CTR)
  * clientId / secret / ttid   — BuildConfig (см. extract_creds.py)
  * путь                       — {mobileApiUrl}/api.json
  * тело запроса               — application/x-www-form-urlencoded:
                                 a, v, clientId, os, appVersion, lang, ttid,
                                 deviceId, et, requestId, time, postData, sign
  * строка подписи             — отсортированные по имени параметры из белого
                                 списка, склеенные через "||", вид "k=v";
                                 postData подменяется на «повёрнутый» md5

    sign_string = "a=...||appVersion=...||clientId=...||...||v=..."
    postData_md5 = md5_hex(postData)
    postData_sign = md5[8:16] + md5[0:8] + md5[24:32] + md5[16:24]   # swapSignString

ЧЕГО НЕ ХВАТАЕТ: сама функция подписи. В APK 7.13.x она вынесена в native
(libthing_security.so), и ключ берётся не из appSecret напрямую, а из
зашифрованного ресурса assets/t_s.bmp (fallback — assets/fixed_key.bmp).
Поэтому HMAC-SHA256(secret, sign_string) сервер НЕ принимает
(ответ SING_VALIDATE_FALED) — см. REPORT.md, раздел 6.

Модуль оставлен как рабочий каркас: достаточно подставить корректную
`sign_fn`, чтобы весь клиент заработал.

    from tuya_mobile import MobileAPI
    api = MobileAPI(appkey, secret, region="eu")
    api.sign_fn = lambda s: ...        # <- сюда реальную подпись
    api.login_email("me@example.com", "password")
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

# хосты из расшифрованного assets/thing_domains_v1/regions
REGION_HOSTS = {
    "eu": "https://a1-eu.lifeaiot.com",
    "in": "https://a1-in.lifeaiot.com",
    "az": "https://a1-us.lifeaiot.com",
    "us": "https://a1-us.lifeaiot.com",
    "ru": "https://a1.iot334.com",
}

# белый список параметров, участвующих в подписи
# (ThingApiSignManager.bdpdqbp)
SIGN_KEYS = {
    "a", "v", "lat", "lon", "lang", "deviceId", "appVersion", "ttid", "h5",
    "h5Token", "os", "clientId", "postData", "time", "requestId", "et",
    "n4h5", "sid", "chKey", "sp",
}

SEP = "||"   # com.thingclips.sdk.mqtt.pdqppqb.pbpdbqp


def swap_md5(text: str) -> str:
    """ThingApiSignManager.postDataMD5Hex -> swapSignString."""
    h = hashlib.md5(text.encode()).hexdigest()
    return h[8:16] + h[0:8] + h[24:32] + h[16:24]


def build_sign_string(params: dict) -> str:
    parts = []
    for key in sorted(params):
        val = params[key]
        if key in SIGN_KEYS and val not in (None, ""):
            if key == "postData":
                val = swap_md5(val)
            parts.append(f"{key}={val}")
    return SEP.join(parts)


def naive_sign(secret: str):
    """Заведомо неверная для 7.13.x, но исторически рабочая схема (3.x SDK)."""
    def _f(sign_string: str) -> str:
        return hmac.new(secret.encode(), sign_string.encode(), hashlib.sha256).hexdigest().upper()
    return _f


class MobileAPI:
    def __init__(self, appkey: str, secret: str, region: str = "eu",
                 ttid: str = "smartlife", app_version: str = "7.13.6",
                 device_id: str | None = None, timeout: int = 25):
        self.appkey = appkey
        self.secret = secret
        self.host = REGION_HOSTS.get(region.lower(), REGION_HOSTS["eu"]) + "/api.json"
        self.ttid = ttid
        self.app_version = app_version
        self.device_id = device_id or uuid.uuid4().hex[:16]
        self.timeout = timeout
        self.token: str | None = None
        self.refresh_token: str | None = None
        self.sign_fn = naive_sign(secret)

    # ------------------------------------------------------------------ core

    def _params(self, api: str, version: str, post: dict | None) -> dict:
        p = {
            "a": api,
            "v": version,
            "clientId": self.appkey,
            "os": "Android",
            "appVersion": self.app_version,
            "lang": "en",
            "ttid": self.ttid,
            "deviceId": self.device_id,
            "et": "3",
            "requestId": str(uuid.uuid4()),
            "time": str(int(time.time())),
        }
        if post is not None:
            p["postData"] = json.dumps(post, separators=(",", ":"), ensure_ascii=False)
        if self.token:
            p["sid"] = self.token
        return p

    def call(self, api: str, version: str = "1.0", post: dict | None = None) -> dict:
        params = self._params(api, version, post)
        params["sign"] = self.sign_fn(build_sign_string(params))
        body = urllib.parse.urlencode(params).encode()
        req = urllib.request.Request(
            self.host, data=body, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "User-Agent": f"Thing/{self.app_version}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
        try:
            return json.loads(raw) if raw else {"success": False, "errorCode": "EMPTY"}
        except json.JSONDecodeError:
            return {"success": False, "errorCode": "BAD_JSON", "raw": raw[:400]}

    # ------------------------------------------------------------------ api

    def login_email(self, email: str, password: str, country_code: str = "44") -> dict:
        """passwd в приложении передаётся уже хешированным (md5)."""
        return self.call("thing.m.user.email.password.login", "1.0", {
            "countryCode": country_code,
            "email": email,
            "passwd": hashlib.md5(password.encode()).hexdigest(),
            "group": '{"group": 1}',
        })

    def login_mobile(self, phone: str, password: str, country_code: str = "7") -> dict:
        return self.call("thing.m.user.mobile.passwd.login", "1.0", {
            "countryCode": country_code,
            "mobile": phone,
            "passwd": hashlib.md5(password.encode()).hexdigest(),
            "group": '{"group": 1}',
        })

    def device_list(self, gid: int | None = None) -> dict:
        post = {"gid": gid} if gid else {}
        return self.call("thing.m.device.list", "1.0", post)

    def device_get(self, dev_id: str) -> dict:
        return self.call("thing.m.device.get", "1.0", {"devId": dev_id})

    def scene_list(self, gid: int | None = None) -> dict:
        post = {"gid": gid} if gid else {}
        return self.call("thing.m.scene.list", "1.0", post)

    def scene_execute(self, scene_id: str) -> dict:
        return self.call("thing.m.scene.execute", "1.0", {"sceneId": scene_id})


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 3:
        print("usage: python tuya_mobile.py <appkey> <secret> [region]")
        print("  проверяет связность и формат запроса (подпись пока наивная)")
        raise SystemExit(2)

    api = MobileAPI(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "eu")
    print("host:", api.host)
    print("sign string sample:")
    print(" ", build_sign_string(api._params("thing.m.user.info.get", "1.0", None)))
    print("response:", api.call("thing.m.user.info.get"))
