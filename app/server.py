#!/usr/bin/env python3
"""
Tuya PC Panel — локальный сервер приложения.

  python run.py            -> http://127.0.0.1:8777

Схема:
  облако (Tuya openapi)  -> список устройств, localKey, спецификации DP, сцены
  LAN  (порт 6668)       -> быстрое управление и опрос статуса
  облако                 -> запасной путь управления + сцены

Файлы состояния (рядом, в корне проекта):
  config.json   — регион + Access ID/Secret (не коммитить!)
  devices.json  — кэш устройств: id, имя, local_key, ip, версия, spec
"""

from __future__ import annotations

import itertools
import json
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from history import History  # noqa: E402
from tuya_cloud import TuyaCloud, TuyaCloudError  # noqa: E402
from tuya_local import TuyaDevice, TuyaLocalError, discover  # noqa: E402

CONFIG = os.path.join(ROOT, "config.json")
DEVICES = os.path.join(ROOT, "devices.json")
HISTORY = os.path.join(ROOT, "data", "history.db")
WEB = os.path.join(ROOT, "app", "web")

LOCK = threading.Lock()
HIST = History(HISTORY)
POLL_ENABLED = True
POLL_INTERVAL = 60          # секунды между срезами истории

# какие DP рисовать на графиках в первую очередь
CHART_PRIORITY = [
    "va_temperature", "temp_current", "va_humidity", "humidity_value",
    "cur_power", "cur_voltage", "cur_current", "battery_percentage",
]
# «настроечные» DP — на графике это шум
CHART_SKIP = {
    "maxtemp_set", "minitemp_set", "maxhum_set", "minihum_set", "minhum_set",
    "temp_sampling", "temp_unit_convert", "temp_alarm", "hum_alarm",
    "countdown_1", "switch", "charge_state",
}
CHART_COLORS = ["#0d9488", "#d97706", "#2563eb", "#7c3aed"]

# --- защита от CSRF и DNS-rebinding ----------------------------------------
# Сервер слушает только 127.0.0.1, но этого мало: без проверки Origin/Host
# любой сайт, открытый в браузере, мог бы (а) дёргать /api/control простым
# no-cors POST с Content-Type: text/plain — preflight не вызывается, а тело
# мы разбираем как JSON, и (б) читать /api/state через DNS-rebinding, подменив
# домен на 127.0.0.1. Поэтому проверяем оба заголовка и требуем у POST
# application/json (такой запрос уже не «простой» и упрётся в preflight).
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

# страница полностью самодостаточна: ни CDN, ни внешних шрифтов
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
       "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'")


def _host_only(value: str) -> str:
    """Имя хоста из заголовка Host или Origin: без схемы и порта."""
    value = (value or "").strip().lower()
    if "://" in value:
        value = value.split("://", 1)[1]
    if value.startswith("["):                       # [::1]:8777
        return value[1:].split("]", 1)[0]
    return value.rsplit(":", 1)[0] if ":" in value else value


def load_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def save_json(path: str, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _snapshot(spec: dict, status: list) -> dict:
    """{dp_id: значение} из облачного status (он приходит по code)."""
    code_to_dp = {
        it.get("code"): it.get("dp_id")
        for it in spec.get("status", []) + spec.get("functions", [])
        if it.get("dp_id") is not None
    }
    out = {}
    for item in status:
        dp = code_to_dp.get(item.get("code"))
        if dp is not None:
            out[str(dp)] = item.get("value")
    return out


class App:
    def __init__(self):
        self.cfg = load_json(CONFIG, {})
        self.db = load_json(DEVICES, {"devices": {}, "scenes": [], "ips": {}})
        self.cloud: TuyaCloud | None = None
        self._spec_cache: dict[str, dict] = {}
        # облако подключается в serve(), а не здесь: импорт модуля (например,
        # в тестах) не должен ни лезть в сеть, ни падать без config.json

    # ------------------------------------------------------------ cloud

    def ensure_cloud(self) -> bool:
        """Подключиться к облаку, если реквизиты есть. True — подключено.

        Раньше подключение происходило в __init__ и при неверном секрете
        приложение падало на старте. Теперь оно стартует, а UI показывает
        экран настройки, где реквизиты можно ввести заново.
        """
        if self.cloud is None and self._creds()[1]:
            try:
                self._connect()
            except Exception as e:  # noqa: BLE001
                print(f"[облако] не подключиться: {type(e).__name__}: {e}", flush=True)
        return self.cloud is not None

    def _creds(self) -> tuple[str, str, str]:
        """region, access_id, access_secret: сначала config.json, потом окружение.

        Значения из окружения в config.json не попадают: иначе `set_settings`
        записал бы их на диск при первой же смене тарифа.
        """
        return (
            self.cfg.get("region") or os.environ.get("TUYA_REGION") or "eu",
            self.cfg.get("access_id") or os.environ.get("TUYA_ACCESS_ID", ""),
            self.cfg.get("access_secret") or os.environ.get("TUYA_ACCESS_SECRET", ""),
        )

    def _connect(self):
        region, access_id, access_secret = self._creds()
        self.cloud = TuyaCloud(access_id, access_secret, region)
        self.cloud.connect()

    def setup(self, region: str, access_id: str, access_secret: str):
        # update, а не замена: тариф и валюта из config.json должны пережить
        # повторную привязку аккаунта
        self.cfg.update({"region": region, "access_id": access_id,
                         "access_secret": access_secret})
        self._connect()
        save_json(CONFIG, self.cfg)
        return self.sync()

    def sync(self) -> dict:
        if not self.cloud:
            raise RuntimeError("нет доступа к облаку: заполните Access ID/Secret")
        self._spec_cache.clear()          # спеки могли поменяться
        devs = self.cloud.devices()
        try:
            scenes = self.cloud.scenes()
        except TuyaCloudError:
            scenes = []

        ips = self.db.get("ips", {})
        store = {}
        for d in devs:
            did = d["id"]
            spec = self._spec(did)
            try:
                ver = float(d.get("version") or 3.3)
            except (TypeError, ValueError):
                ver = 3.3
            store[did] = {
                "id": did,
                "name": d.get("name") or did,
                "category": d.get("category", ""),
                "product_name": d.get("product_name", ""),
                "model": d.get("model", ""),
                "online": bool(d.get("online")),
                "local_key": d.get("local_key", ""),
                "ip": ips.get(did, ""),
                "version": ver,
                "sub": bool(d.get("sub")),
                "dps": _snapshot(spec, d.get("status") or []),
                "spec": spec,
            }

        scenes, automations, scenes_error = self._load_scenes()
        self.db = {"devices": store, "scenes": scenes, "automations": automations,
                   "scenes_error": scenes_error, "ips": ips}
        save_json(DEVICES, self.db)
        # первый срез истории сразу, не дожидаясь опроса
        for did, d in store.items():
            if d.get("dps"):
                HIST.add(did, d["dps"])
        return self.state()

    def _spec(self, dev_id: str) -> dict:
        if dev_id in self._spec_cache:
            return self._spec_cache[dev_id]
        try:
            raw = self.cloud.specifications(dev_id) if self.cloud else {}
        except TuyaCloudError:
            raw = {}
        spec = {
            "category": raw.get("category", ""),
            "functions": raw.get("functions", []),
            "status": raw.get("status", []),
        }
        self._spec_cache[dev_id] = spec
        return spec

    def _load_scenes(self) -> tuple[list, list, dict | str]:
        """Сцены и автоматизации: (scenes, automations, ошибка).

        Ошибка — код для UI (`{"code": ...}`), а не готовая фраза: так текст
        переводится на стороне клиента. Строка остаётся только для совместимости
        со старым форматом.
        """
        scenes: list = []
        automations: list = []

        try:
            scenes = self.cloud.scenes()            # type: ignore[union-attr]
            automations = self.cloud.automations()  # type: ignore[union-attr]
            return scenes, automations, ""
        except TuyaCloudError as e:
            err = e

        if err.code != "28841106":
            return scenes, automations, {"code": "cloud", "detail": f"{err.code}: {err.msg}"}

        # Проверим устаревший Scene Linkage (iot-02): он часто включён вместо
        # нужного сервиса, и по его ответу видно, в чём именно дело.
        try:
            legacy = self.cloud.scenes_legacy()     # type: ignore[union-attr]
        except TuyaCloudError:
            legacy = None

        if legacy is None:
            hint: dict | str = {"code": "no_scene_api"}
        elif legacy:
            scenes = legacy
            hint = {"code": "linkage_partial", "n": len(legacy)}
        else:
            hint = {"code": "linkage_empty"}
        return scenes, automations, hint

    def scan(self) -> dict:
        found = discover(12.0)
        ips = self.db.setdefault("ips", {})
        matched = 0
        for f in found:
            dev = self.db["devices"].get(f["id"])
            if not dev:
                continue                     # чужое устройство в сети — пропускаем
            matched += 1
            ips[f["id"]] = f["ip"]
            dev["ip"] = f["ip"]              # DHCP мог выдать другой адрес
            try:
                if f.get("version"):
                    dev["version"] = float(f["version"])
            except ValueError:
                pass
        save_json(DEVICES, self.db)
        return {"found": found, "matched": matched, "ips": ips}

    # ------------------------------------------------------------ control

    def _local(self, dev: dict) -> TuyaDevice | None:
        if not (dev.get("ip") and dev.get("local_key")):
            return None
        return TuyaDevice(dev["id"], dev["ip"], dev["local_key"], float(dev.get("version") or 3.3))

    def control(self, dev_id: str, dps: dict, prefer: str = "local") -> dict:
        dev = self.db["devices"].get(dev_id)
        if not dev:
            raise KeyError(dev_id)

        code_of = {}
        for item in dev["spec"].get("functions", []) + dev["spec"].get("status", []):
            if item.get("dp_id") is not None:
                code_of[str(item["dp_id"])] = item.get("code")

        errors = []
        if prefer == "local":
            local = self._local(dev)
            if local:
                try:
                    local.set_dps({str(k): v for k, v in dps.items()})
                    return {"ok": True, "via": "lan"}
                except (TuyaLocalError, OSError) as e:
                    errors.append(f"lan: {e}")

        cmds = []
        for k, v in dps.items():
            code = code_of.get(str(k), str(k))
            cmds.append({"code": code, "value": v})
        try:
            self.cloud.commands(dev_id, cmds)  # type: ignore[union-attr]
            return {"ok": True, "via": "cloud"}
        except Exception as e:  # noqa: BLE001
            errors.append(f"cloud: {e}")
            raise RuntimeError("; ".join(errors)) from None

    def status(self, dev_id: str) -> dict:
        dev = self.db["devices"].get(dev_id)
        if not dev:
            raise KeyError(dev_id)
        local = self._local(dev)
        if local:
            try:
                dps = local.status()
                return {"via": "lan", "dps": {str(k): v for k, v in dps.items()}}
            except (TuyaLocalError, OSError):
                pass
        res = self.cloud.status(dev_id)  # type: ignore[union-attr]
        return {"via": "cloud", "dps": _snapshot(dev["spec"], res)}

    def status_all(self) -> dict:
        """Статусы всех устройств: одно обращение в облако + LAN где доступно."""
        out: dict[str, dict] = {}
        if self.cloud:
            try:
                for d in self.cloud.devices():
                    out[d["id"]] = _snapshot(self._spec(d["id"]), d.get("status") or [])
            except Exception:  # noqa: BLE001
                pass
        for did, dev in self.db["devices"].items():
            local = self._local(dev)
            if not local:
                continue
            try:
                out[did] = {str(k): v for k, v in local.status().items()}
            except (TuyaLocalError, OSError):
                continue
        return {"dps": out}

    # ------------------------------------------------------------ история

    PERIODS: ClassVar[dict[str, tuple[int, int]]] = {
        "1h": (3600, 60), "24h": (86400, 300), "7d": (604800, 1800),
        "30d": (2592000, 7200),
    }

    @staticmethod
    def _nice_step(span: int, target: int = 320) -> int:
        raw = max(60, span / max(1, target))
        for s in (60, 120, 300, 600, 900, 1800, 3600, 7200,
                  10800, 21600, 43200, 86400):
            if raw <= s:
                return s
        return 86400

    def chart_dps(self, dev: dict) -> list[dict]:
        """Какие DP показывать на графике: сначала осмысленные, потом любые числа."""
        items = {i.get("code"): i for i in dev["spec"].get("status", [])
                 if i.get("dp_id") is not None}
        chosen = [items[c] for c in CHART_PRIORITY if c in items]
        if not chosen:
            chosen = [it for code, it in items.items()
                      if code not in CHART_SKIP and it.get("type") in ("Integer", "Float")]
        return chosen[:4]

    def history(self, dev_id: str, period: str = "24h") -> dict:
        dev = self.db["devices"].get(dev_id)
        if not dev:
            raise KeyError(dev_id)

        now = int(time.time())
        if period == "all":
            first = min((HIST.bounds(dev_id, str(it["dp_id"]))[0]
                         for it in self.chart_dps(dev)), default=0) or now - 86400
            start = first
            step = self._nice_step(max(60, now - start))
        else:
            span, step = self.PERIODS.get(period, self.PERIODS["24h"])
            start = now - span

        series = []
        for idx, it in enumerate(self.chart_dps(dev)):
            dp = str(it["dp_id"])
            pts = HIST.query(dev_id, dp, start, now, step)
            vals = self._parse_values(it.get("values"))
            scale = int(vals.get("scale") or 0)
            k = 10 ** scale
            st = HIST.stats(dev_id, dp, start, now)
            series.append({
                "dp": dp,
                "code": it.get("code"),
                "label": it.get("code"),
                "unit": vals.get("unit", ""),
                "scale": scale,
                "color": CHART_COLORS[idx % len(CHART_COLORS)],
                # даже пустая серия отдаётся: UI рисует каркас, а не «нет данных»
                "points": [[ts, round(v / k, max(0, scale) + 1)] for ts, v in pts],
                "empty": not pts,
                "ymin": None if vals.get("min") is None else round(vals["min"] / k, 2),
                "ymax": None if vals.get("max") is None else round(vals["max"] / k, 2),
                "stats": {
                    "min": None if st["min"] is None else round(st["min"] / k, 2),
                    "max": None if st["max"] is None else round(st["max"] / k, 2),
                    "avg": None if st["avg"] is None else round(st["avg"] / k, 2),
                    "count": st["count"],
                },
            })

        return {"device_id": dev_id, "period": period, "from": start,
                "to": now, "step": step, "series": series,
                "energy": self._energy(dev_id, dev, start, now),
                "samples": HIST.total()}

    def _energy(self, dev_id: str, dev: dict, start: int, end: int) -> dict | None:
        """Расход за период и стоимость по зонам тарифа.

        Считаем интегрированием `cur_power` по нашим же замерам, а не по
        счётчику `add_ele`: у Tuya-реле он обновляется рывками и врёт в разы
        (при нагрузке 2 кВт за сутки прибавляет 0.02 кВт·ч).

        Тариф двухзонный: день (07:00–23:00) и ночь (23:00–07:00). Каждый
        интервал между замерами относится к зоне по времени его начала —
        при шаге опроса в минуту погрешность на границе ничтожна.
        """
        power = next((it for it in dev["spec"].get("status", [])
                      if it.get("code") == "cur_power" and it.get("dp_id") is not None), None)
        if not power:
            return None

        vals = self._parse_values(power.get("values"))
        k = 10 ** int(vals.get("scale") or 0)
        pts = HIST.raw(dev_id, str(power["dp_id"]), start, end)
        if len(pts) < 2:
            return None

        day_price = float(self.cfg.get("tariff_day") or 0)
        night_price = float(self.cfg.get("tariff_night") or 0)
        flat = float(self.cfg.get("tariff") or 0)
        day_start = int(self.cfg.get("tariff_day_start") or 7)
        night_start = int(self.cfg.get("tariff_night_start") or 23)

        kwh_day = kwh_night = 0.0
        for (t0, v0), (t1, v1) in itertools.pairwise(pts):
            dt = min(t1 - t0, 300)          # разрыв больше 5 мин — считаем как 5 мин
            e = (v0 + v1) / 2 / k * dt / 3600 / 1000
            hour = time.localtime(t0).tm_hour
            if hour >= night_start or hour < day_start:
                kwh_night += e
            else:
                kwh_day += e

        kwh = kwh_day + kwh_night
        if day_price > 0 or night_price > 0:
            cost = kwh_day * day_price + kwh_night * night_price
            price = None
        elif flat > 0:
            cost = kwh * flat
            price = flat
        else:
            cost = None
            price = 0.0

        return {
            "dp": str(power["dp_id"]),
            "kwh": round(kwh, 3),
            "kwh_day": round(kwh_day, 3),
            "kwh_night": round(kwh_night, 3),
            "price": price,
            "price_day": day_price or None,
            "price_night": night_price or None,
            "cost": round(cost, 2) if cost is not None else None,
            "currency": self.cfg.get("currency", "₽"),
            "samples": len(pts),
        }

    @staticmethod
    def _parse_values(raw) -> dict:
        if isinstance(raw, dict):
            return raw
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return {}

    def trigger_scene(self, scene_id: str) -> dict:
        legacy = any(
            s.get("_legacy") for s in self.db.get("scenes", [])
            if s.get("scene_id") == scene_id
        )
        self.cloud.trigger_scene(scene_id, legacy=legacy)  # type: ignore[union-attr]
        return {"ok": True}

    # ------------------------------------------------------------ state

    @staticmethod
    def lan_state(dev: dict) -> dict:
        """Почему устройство управляется (или нет) по локальной сети.

        Отдаём только ключ: человеческий текст и подсказку подставляет UI,
        чтобы приложение работало на двух языках без правок сервера.
        """
        if dev.get("sub"):
            return {"ok": False, "key": "zigbee"}
        if not dev.get("local_key"):
            return {"ok": False, "key": "no_key"}
        try:
            ver = float(dev.get("version") or 3.3)
        except (TypeError, ValueError):
            ver = 3.3
        if ver >= 3.5:
            return {"ok": False, "key": "proto35"}
        if not dev.get("ip"):
            return {"ok": False, "key": "no_ip"}
        return {"ok": True, "key": "ok"}

    def state(self) -> dict:
        devices = []
        for dev in self.db["devices"].values():
            item = dict(dev)
            item["lan"] = self.lan_state(item)
            devices.append(item)
        region, access_id, _ = self._creds()
        return {
            "configured": bool(access_id),
            "region": region,
            "tariff": float(self.cfg.get("tariff") or 0),
            "tariff_day": float(self.cfg.get("tariff_day") or 0),
            "tariff_night": float(self.cfg.get("tariff_night") or 0),
            "currency": self.cfg.get("currency", "₽"),
            "devices": devices,
            "scenes": self.db.get("scenes", []),
            "automations": self.db.get("automations", []),
            "scenes_error": self.db.get("scenes_error", ""),
        }

    def set_settings(self, body: dict) -> dict:
        """Тариф на электричество — вводится вручную, хранится в config.json.

        Поддерживает две зоны (день/ночь) и плоскую цену как запасной вариант.
        """
        def price(key: str) -> float:
            try:
                val = float(str(body[key]).replace(",", "."))
            except (TypeError, ValueError):
                raise ValueError("тариф должен быть числом") from None
            if val < 0:
                raise ValueError("тариф не может быть отрицательным")
            return round(val, 4)

        for key in ("tariff", "tariff_day", "tariff_night"):
            if key in body:
                self.cfg[key] = price(key)
        if "currency" in body:
            cur = str(body["currency"]).strip()[:5]
            self.cfg["currency"] = cur or "₽"
        save_json(CONFIG, self.cfg)
        return {
            "ok": True,
            "tariff": float(self.cfg.get("tariff") or 0),
            "tariff_day": float(self.cfg.get("tariff_day") or 0),
            "tariff_night": float(self.cfg.get("tariff_night") or 0),
            "currency": self.cfg.get("currency", "₽"),
        }


APP = App()


class Handler(BaseHTTPRequestHandler):
    server_version = "TuyaPCPanel/1.0"

    def log_message(self, fmt, *args):  # тише в консоли
        pass

    # -------------------------------------------------------------- utils

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code: int = 200):
        self._send(code, json.dumps(data, ensure_ascii=False).encode())

    def _guard(self, need_json: bool = False) -> bool:
        """Пустить запрос или отказать. True — можно обслуживать.

        Host обязателен всегда (защита от DNS-rebinding), Origin — если браузер
        его прислал. Для POST дополнительно требуем application/json: иначе
        запрос считается «простым» и уходит без preflight.
        """
        if _host_only(self.headers.get("Host", "")) not in LOCAL_HOSTS:
            self._json({"error": "bad host"}, 403)
            return False
        origin = self.headers.get("Origin")
        if origin and _host_only(origin) not in LOCAL_HOSTS:
            self._json({"error": "bad origin"}, 403)
            return False
        if need_json:
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self._json({"error": "content-type must be application/json"}, 415)
                return False
        return True

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    # -------------------------------------------------------------- routes

    def do_GET(self):
        if not self._guard():
            return
        path = urllib.parse.urlparse(self.path).path
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        try:
            if path in ("/", "/index.html"):
                with open(os.path.join(WEB, "index.html"), "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if path == "/api/state":
                return self._json(APP.state())
            if path == "/api/status":
                return self._json(APP.status(qs.get("device_id", [""])[0]))
            if path == "/api/status_all":
                return self._json(APP.status_all())
            if path == "/api/history":
                return self._json(APP.history(
                    qs.get("device_id", [""])[0],
                    qs.get("period", ["24h"])[0],
                ))
        except Exception as e:  # noqa: BLE001
            return self._json({"error": str(e)}, 500)
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._guard(need_json=True):
            return
        path = urllib.parse.urlparse(self.path).path
        body = self._body()
        try:
            with LOCK:
                if path == "/api/setup":
                    return self._json(APP.setup(
                        body.get("region", "eu"),
                        body.get("access_id", "").strip(),
                        body.get("access_secret", "").strip(),
                    ))
                if path == "/api/sync":
                    return self._json(APP.sync())
                if path == "/api/scan":
                    # сканирование сети пишет в devices.json — это POST, не GET
                    return self._json(APP.scan())
                if path == "/api/control":
                    return self._json(APP.control(
                        body["device_id"], body.get("dps", {}), body.get("prefer", "local")
                    ))
                if path == "/api/scene":
                    return self._json(APP.trigger_scene(body["scene_id"]))
                if path == "/api/settings":
                    return self._json(APP.set_settings(body))
        except TuyaCloudError as e:
            return self._json({"error": f"cloud {e.code}: {e.msg}"}, 400)
        except Exception as e:  # noqa: BLE001
            return self._json({"error": str(e)}, 400)
        return self._json({"error": "not found"}, 404)


def start_poller(interval: int = POLL_INTERVAL):
    """Фоновый опрос: раз в N секунд складывает срез значений в историю."""
    if not POLL_ENABLED:
        return

    last_snap: dict[tuple[str, str], tuple[object, int]] = {}

    def dedup(snapshot: dict, ts: int, window: int = 300) -> dict:
        """Не пишем значение, если оно не изменилось за последние 5 минут.

        Без этого в базу каждую минуту ложатся все DP всех устройств —
        включая калибровки и настройки, которые не меняются никогда:
        ~8 МБ в сутки на ровном месте.
        """
        out: dict[str, dict] = {}
        for dev_id, dps in snapshot.items():
            keep = {}
            for dp, val in dps.items():
                key = (dev_id, str(dp))
                prev = last_snap.get(key)
                if prev is not None and prev[0] == val and ts - prev[1] < window:
                    continue
                keep[str(dp)] = val
                last_snap[key] = (val, ts)
            if keep:
                out[dev_id] = keep
        return out

    def loop():
        last_prune = 0.0
        last_err = 0.0
        while True:
            try:
                if APP.cloud:
                    snap = APP.status_all().get("dps", {})
                    if snap:
                        now = int(time.time())
                        HIST.add_many(dedup(snap, now), now)
                if time.time() - last_prune > 86400:
                    HIST.prune()
                    last_prune = time.time()
            except Exception as e:  # noqa: BLE001
                # молча глотать нельзя: однажды это уже дало 14 часов без данных
                if time.time() - last_err > 300:
                    print(f"[опрос] ошибка: {type(e).__name__}: {e}", flush=True)
                    last_err = time.time()
            time.sleep(max(10, interval))

    threading.Thread(target=loop, daemon=True, name="status-poller").start()


def serve(port: int = 8777):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    APP.ensure_cloud()
    start_poller()
    print(f"Tuya PC Panel -> http://127.0.0.1:{port}", flush=True)
    # счётчик истории печатаем в фоне: обращение к БД не должно задерживать
    # serve_forever(), иначе порт слушается, а запросы висят в очереди
    threading.Thread(target=_print_history_stats, daemon=True).start()
    httpd.serve_forever()


def _print_history_stats():
    try:
        print(f"история: {HISTORY} ({HIST.total()} точек)", flush=True)
    except Exception:  # noqa: BLE001
        print(f"история: {HISTORY}", flush=True)


if __name__ == "__main__":
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else 8777)
