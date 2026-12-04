#!/usr/bin/env python3
"""
SmartLife APK -> реквизиты доступа, хосты API и карта регионов.

Что вытаскивает:

  1. THING_SMART_APPKEY / THING_SMART_SECRET / TTID / версию  — из BuildConfig
     (нужна декомпиляция jadx, класс com/thingclips/sample/BuildConfig).
  2. assets/thing_domains_v1/regions — зашифрованная карта регион -> хосты.
     Формат: base64( key[32] || iv[16] || AES-CTR(payload) ).
     Ключ лежит прямо в файле, поэтому расшифровка не требует ничего, кроме
     этого же файла (см. DomainHelper.parseDomainsConfig в APK).
  3. Список регионов с mobileApiUrl / mqtt / fusion.

Использование:

    python extract_creds.py SmartLife.apk                 # всё сразу
    python extract_creds.py SmartLife.apk --src D:/sl/src  # если jadx уже отработал
    python extract_creds.py SmartLife.apk --json out.json

Зависимости: pycryptodome (для regions), jadx (для BuildConfig).
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

try:
    from Crypto.Cipher import AES
except ImportError:  # pragma: no cover
    AES = None

JADX_CANDIDATES = [
    os.environ.get("JADX", ""),
    r"D:\FimiReverse\jadx\bin\jadx.bat",
    shutil.which("jadx") or "",
]


# ---------------------------------------------------------------- APK / split

def open_base_apk(path: str, workdir: str) -> str:
    """Вернуть путь к настоящему APK. Поддерживает .xapk/.apks (zip с *.apk)."""
    if not zipfile.is_zipfile(path):
        raise SystemExit(f"{path}: не zip/apk")
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if "AndroidManifest.xml" in names:
            return path
        inner = [n for n in names if n.lower().endswith(".apk")]
        if not inner:
            raise SystemExit("внутри архива нет APK и нет AndroidManifest.xml")
        # базовый APK — самый крупный
        base = max(inner, key=lambda n: z.getinfo(n).file_size)
        out = os.path.join(workdir, os.path.basename(base))
        with z.open(base) as src, open(out, "wb") as dst:
            shutil.copyfileobj(src, dst)
        print(f"[i] split-бандл: базовый APK -> {out}")
        return out


def read_asset(apk: str, name: str) -> bytes | None:
    with zipfile.ZipFile(apk) as z:
        try:
            return z.read(name)
        except KeyError:
            return None


# ---------------------------------------------------------------- regions

def decrypt_regions(raw: bytes) -> list[dict]:
    """assets/thing_domains_v1/regions -> список регионов с хостами."""
    if AES is None:
        raise SystemExit("нужен pycryptodome: pip install pycryptodome")
    blob = base64.b64decode(re.sub(rb"\s+", b"", raw))
    key, body = blob[:32], blob[32:]
    iv, ct = body[:16], body[16:]
    plain = AES.new(key, AES.MODE_CTR, nonce=b"", initial_value=iv).decrypt(ct)
    text = plain.decode("utf-8", "replace").replace('\\"', '"')
    return json.loads(text)


# ---------------------------------------------------------------- BuildConfig

def find_jadx() -> str | None:
    for c in JADX_CANDIDATES:
        if c and os.path.exists(c):
            return c
    return None


def decompile(apk: str, outdir: str, jadx: str) -> str:
    """Полная декомпиляция без ресурсов (быстро и достаточно для BuildConfig)."""
    print(f"[i] jadx -> {outdir} (может занять 5-15 минут)")
    cmd = [jadx, "--no-res", "--show-bad-code", "-d", outdir, apk]
    if jadx.endswith(".bat"):
        cmd = ["cmd", "/c"] + cmd
    subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return outdir


def read_buildconfig(src: str) -> dict:
    """Найти BuildConfig с THING_SMART_APPKEY в дереве jadx."""
    hits = []
    for root, _dirs, files in os.walk(src):
        if "BuildConfig.java" in files:
            p = os.path.join(root, "BuildConfig.java")
            try:
                text = open(p, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            if "THING_SMART_APPKEY" in text:
                hits.append((p, text))
    if not hits:
        raise SystemExit("BuildConfig с THING_SMART_APPKEY не найден — jadx не отработал?")

    p, text = hits[0]

    def grab(field: str) -> str:
        m = re.search(rf'{field}\s*=\s*"([^"]*)"', text)
        if m:
            return m.group(1)
        m = re.search(rf"{field}\s*=\s*(-?\d+)", text)
        return m.group(1) if m else ""

    return {
        "source": p,
        "appkey": grab("THING_SMART_APPKEY"),
        "secret": grab("THING_SMART_SECRET"),
        "ttid": grab("THING_SMART_TTID"),
        "application_id": grab("APPLICATION_ID"),
        "version_name": grab("VERSION_NAME"),
        "version_code": grab("VERSION_CODE"),
        "flavor": grab("FLAVOR"),
    }


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description="SmartLife APK credential extractor")
    ap.add_argument("apk")
    ap.add_argument("--src", help="готовое дерево jadx (пропустить декомпиляцию)")
    ap.add_argument("--jadx", help="путь к jadx/jadx.bat")
    ap.add_argument("--json", help="сохранить результат в JSON")
    args = ap.parse_args()

    work = tempfile.mkdtemp(prefix="slre_")
    apk = open_base_apk(args.apk, work)

    result: dict = {"apk": os.path.abspath(args.apk)}

    # 1) карта регионов — не требует декомпиляции
    raw = read_asset(apk, "assets/thing_domains_v1/regions")
    if raw:
        regions = decrypt_regions(raw)
        result["regions"] = [
            {
                "region": r.get("region"),
                "default": bool(r.get("defaultConfig")),
                "mobile_api": r["regionConfig"].get("mobileApiUrl"),
                "fusion": r["regionConfig"].get("fusionUrl"),
                "mqtt": r["regionConfig"].get("mobileMqttsUrl"),
                "px_api": r["regionConfig"].get("pxApiUrl"),
            }
            for r in regions
        ]
    else:
        result["regions"] = []

    # 2) BuildConfig — через jadx
    src = args.src
    if not src:
        jadx = args.jadx or find_jadx()
        if not jadx:
            print("[!] jadx не найден: укажите --jadx или --src", file=sys.stderr)
        else:
            src = decompile(apk, os.path.join(work, "src"), jadx)
    if src:
        result["build_config"] = read_buildconfig(src)
    else:
        result["build_config"] = {}

    # 3) вывод
    bc = result["build_config"]
    print("\n=== реквизиты доступа ===")
    print(f"  clientId (appkey) : {bc.get('appkey','—')}")
    print(f"  secret            : {bc.get('secret','—')}")
    print(f"  ttid              : {bc.get('ttid','—')}")
    print(f"  package           : {bc.get('application_id','—')}")
    print(f"  version           : {bc.get('version_name','—')} ({bc.get('version_code','—')})")
    print(f"  flavor            : {bc.get('flavor','—')}")

    print("\n=== хосты по регионам ===")
    for r in result["regions"]:
        star = "*" if r["default"] else " "
        print(f" {star} {r['region']:3}  {r['mobile_api']:32}  mqtt={r['mqtt']}")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2, ensure_ascii=False)
        print(f"\n[i] сохранено: {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
