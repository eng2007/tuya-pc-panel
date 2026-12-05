"""Smoke-тесты: импорт модулей, защита локального API, история, реквизиты.

Только стандартная библиотека — `python -m unittest discover -s tests`.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import server  # noqa: E402
from history import History  # noqa: E402


class HostParsing(unittest.TestCase):
    """_host_only вытаскивает имя хоста из Host и Origin."""

    def test_host_with_port(self):
        self.assertEqual(server._host_only("127.0.0.1:8777"), "127.0.0.1")
        self.assertEqual(server._host_only("localhost:8777"), "localhost")

    def test_host_without_port(self):
        self.assertEqual(server._host_only("127.0.0.1"), "127.0.0.1")

    def test_ipv6(self):
        self.assertEqual(server._host_only("[::1]:8777"), "::1")

    def test_origin(self):
        self.assertEqual(server._host_only("http://127.0.0.1:8777"), "127.0.0.1")
        self.assertEqual(server._host_only("https://evil.example"), "evil.example")

    def test_case_and_spaces(self):
        self.assertEqual(server._host_only("  LOCALHOST:8777 "), "localhost")

    def test_empty(self):
        self.assertEqual(server._host_only(""), "")
        self.assertEqual(server._host_only(None), "")


class _FakeHandler:
    """Минимальный стенд для Handler._guard: нужны headers и _json."""

    def __init__(self, **headers):
        self.headers = {k.replace("_", "-"): v for k, v in headers.items()}
        self.sent: list[tuple[int, dict]] = []

    def _json(self, data, code: int = 200):
        self.sent.append((code, data))


class Guard(unittest.TestCase):
    """Локальный API не должен отвечать чужим сайтам."""

    def _guard(self, need_json=False, **headers):
        h = _FakeHandler(**headers)
        allowed = server.Handler._guard(h, need_json=need_json)
        return allowed, h.sent

    def test_local_host_ok(self):
        self.assertTrue(self._guard(Host="127.0.0.1:8777")[0])
        self.assertTrue(self._guard(Host="localhost:8777")[0])

    def test_rebinding_blocked(self):
        allowed, sent = self._guard(Host="evil.example")
        self.assertFalse(allowed)
        self.assertEqual(sent[0][0], 403)

    def test_missing_host_blocked(self):
        self.assertFalse(self._guard()[0])

    def test_foreign_origin_blocked(self):
        allowed, sent = self._guard(Host="127.0.0.1:8777",
                                    Origin="https://evil.example")
        self.assertFalse(allowed)
        self.assertEqual(sent[0][0], 403)

    def test_local_origin_ok(self):
        self.assertTrue(self._guard(Host="127.0.0.1:8777",
                                    Origin="http://127.0.0.1:8777")[0])

    def test_post_requires_json(self):
        """Простой no-cors POST с text/plain не должен проходить."""
        allowed, sent = self._guard(need_json=True, Host="127.0.0.1:8777",
                                    Content_Type="text/plain")
        self.assertFalse(allowed)
        self.assertEqual(sent[0][0], 415)

    def test_post_json_ok(self):
        self.assertTrue(self._guard(need_json=True, Host="127.0.0.1:8777",
                                    Content_Type="application/json")[0])

    def test_post_json_with_charset_ok(self):
        self.assertTrue(self._guard(
            need_json=True, Host="127.0.0.1:8777",
            Content_Type="application/json; charset=utf-8")[0])

    def test_get_ignores_content_type(self):
        self.assertTrue(self._guard(Host="127.0.0.1:8777")[0])


class Creds(unittest.TestCase):
    """Реквизиты: config.json важнее окружения, окружение не пишется на диск."""

    def setUp(self):
        self.app = server.App.__new__(server.App)      # без __init__: без сети
        self.app.cfg = {}
        self.app.cloud = None
        self._env = {k: os.environ.pop(k, None)
                     for k in ("TUYA_ACCESS_ID", "TUYA_ACCESS_SECRET", "TUYA_REGION")}

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_empty(self):
        self.assertEqual(self.app._creds(), ("eu", "", ""))

    def test_env_fallback(self):
        os.environ["TUYA_ACCESS_ID"] = "id-from-env"
        os.environ["TUYA_ACCESS_SECRET"] = "secret-from-env"
        os.environ["TUYA_REGION"] = "us"
        self.assertEqual(self.app._creds(), ("us", "id-from-env", "secret-from-env"))

    def test_config_wins(self):
        self.app.cfg = {"region": "in", "access_id": "id-cfg", "access_secret": "s-cfg"}
        os.environ["TUYA_ACCESS_ID"] = "id-from-env"
        self.assertEqual(self.app._creds(), ("in", "id-cfg", "s-cfg"))

    def test_no_cloud_without_creds(self):
        self.assertFalse(self.app.ensure_cloud())
        self.assertIsNone(self.app.cloud)


class HistoryDb(unittest.TestCase):
    """Запись, агрегация и удаление старых точек."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = History(os.path.join(self.dir.name, "t.db"))

    def tearDown(self):
        self.dir.cleanup()

    def test_add_and_total(self):
        self.db.add("dev1", {"1": 235, "2": 401})
        self.assertEqual(self.db.total(), 2)

    def test_query_returns_points(self):
        self.db.add("dev1", {"1": 100})
        pts = self.db.query("dev1", "1", 0, 2 ** 31, 60)
        self.assertTrue(pts)
        self.assertEqual(pts[0][1], 100)

    def test_stats(self):
        # разные ts: ключ (device_id, dp, ts), в одну секунду вторая запись
        # заменила бы первую
        self.db.add("dev1", {"1": 10}, ts=1_700_000_000)
        self.db.add("dev1", {"1": 30}, ts=1_700_000_060)
        st = self.db.stats("dev1", "1", 0, 2 ** 31)
        self.assertEqual(st["min"], 10)
        self.assertEqual(st["max"], 30)
        self.assertEqual(st["count"], 2)

    def test_unknown_device_is_empty(self):
        self.assertEqual(self.db.query("nope", "1", 0, 2 ** 31, 60), [])

    def test_bool_stored_as_number(self):
        self.db.add("dev1", {"1": True})
        pts = self.db.query("dev1", "1", 0, 2 ** 31, 60)
        self.assertEqual(pts[0][1], 1.0)


class LanState(unittest.TestCase):
    """Почему устройство не управляется по LAN — коды, а не текст."""

    def test_ok(self):
        self.assertEqual(
            server.App.lan_state({"local_key": "k", "ip": "10.0.0.1", "version": 3.3}),
            {"ok": True, "key": "ok"},
        )

    def test_zigbee(self):
        self.assertEqual(server.App.lan_state({"sub": True})["key"], "zigbee")

    def test_no_key(self):
        self.assertEqual(server.App.lan_state({"ip": "10.0.0.1"})["key"], "no_key")

    def test_proto35(self):
        st = server.App.lan_state({"local_key": "k", "ip": "10.0.0.1", "version": 3.5})
        self.assertEqual(st["key"], "proto35")

    def test_no_ip(self):
        st = server.App.lan_state({"local_key": "k", "version": 3.3})
        self.assertEqual(st["key"], "no_ip")


class Snapshot(unittest.TestCase):
    """Сопоставление code -> dp_id из спеки."""

    def test_maps_codes_to_dp_ids(self):
        spec = {"status": [{"code": "temp", "dp_id": 1}],
                "functions": [{"code": "switch", "dp_id": 2}]}
        out = server._snapshot(spec, [{"code": "temp", "value": 21},
                                      {"code": "switch", "value": True}])
        self.assertEqual(out, {"1": 21, "2": True})

    def test_unknown_code_skipped(self):
        spec = {"status": [{"code": "temp", "dp_id": 1}]}
        self.assertEqual(server._snapshot(spec, [{"code": "nope", "value": 1}]), {})


if __name__ == "__main__":
    unittest.main()
