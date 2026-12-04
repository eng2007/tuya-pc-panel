# Инструменты Smart Life

Python 3.10+. Зависимости: `pip install pycryptodome` (для LAN и расшифровки
ресурсов APK) и `pip install tinytuya` (поиск устройств в сети). Для
`extract_creds.py` дополнительно нужен jadx.

## Что где

| Скрипт | Назначение |
|---|---|
| `extract_creds.py` | APK → clientId/secret/ttid + расшифрованная карта регионов и хостов |
| `tuya_cloud.py` | официальный Cloud API: устройства, `localKey`, DP-спеки, статус, команды, сцены |
| `tuya_local.py` | LAN-протокол 6668 (3.1–3.4): статус, установка DP, UDP-обнаружение |
| `tuya_mobile.py` | мобильный API приложения — восстановленный формат запроса + каркас (подпись native, см. REPORT §6) |

## Примеры

### Реквизиты из APK

```bash
python extract_creds.py SmartLife-latest.apk --json creds.local.json
```

`creds.local.json` в git не попадает (см. `.gitignore`) — там статические ключи
приложения, им место только на вашей машине.

Если jadx уже отработал, декомпиляцию можно пропустить:

```bash
python extract_creds.py SmartLife-latest.apk --src /path/to/jadx/out
```

Вывод: `clientId`, `secret`, `ttid`, версия, и таблица регионов с
`mobile_api` / `mqtt` / `fusion`.

### Облако

```bash
set TUYA_ACCESS_ID=xxxxxxxx
set TUYA_ACCESS_SECRET=yyyyyyyy
python tuya_cloud.py
```

Список устройств с пометкой, есть ли `localKey`, и список сцен.

### LAN

```bash
# кто есть в сети
python tuya_local.py --discover

# статус
python tuya_local.py --id <devId> --ip 192.168.1.31 --key <localKey> --status

# включить реле (DP 1)
python tuya_local.py --id <devId> --ip 192.168.1.31 --key <localKey> --set 1=true

# яркость 620 (DP 22)
python tuya_local.py --id <devId> --ip 192.168.1.31 --key <localKey> --set 22=620
```

### Мобильный API (каркас)

```bash
python tuya_mobile.py <appkey> <secret> eu
```

Показывает строку подписи и ответ сервера. С `naive_sign` сервер отвечает
`SING_VALIDATE_FALED` — это ожидаемо.

## Форматы (кратко)

**LAN-кадр:** `000055AA | seq | cmd | len | payload | crc32 | 0000AA55`,
`len = len(payload)+8`, AES-128-ECB, ключ = `localKey`, PKCS#7.

**Поиск в сети:** два разных механизма, и это важно.
Старые прошивки (3.1) — широковещание на 6666/6667 с plain-пакетом.
Новые (3.3+) — **только порт 7000**, кадр `6699` с AES-GCM на общем ключе
`md5("yGAdlopoPVldABfn")`, `cmd=0x25`, payload `{"from":"app","ip":"<мой IP>"}`.
Слать только старый пакет бессмысленно — ответа не будет.

**Версии payload:**

| Версия | Формат |
|---|---|
| 3.1 | `AES(payload)`; CONTROL — префикс `3.1` + md5-хвост |
| 3.2/3.3 | `"3.3"` + 12×00 + `AES(payload)` |
| 3.4 | `AES("3.4" + 12×00 + payload)` |
| 3.5 | GCM+HMAC — не поддержано |

**Мобильный API:** `POST {mobileApiUrl}/api.json`,
`a=<метод>&v=<версия>&clientId=…&time=…&postData=<json>&sign=…`,
подпись = `f("k=v" через "||", отсортировано по k)`.

**Cloud API:** `sign = HMAC-SHA256(client_id + access_token + t + nonce +
METHOD\nsha256(body)\n\npath, secret)`, для токена — без `access_token`/`nonce`.

## DP: как понять, что крутить

`dp_id` и `code` приходят из `/v1.0/devices/{id}/specifications`. По `type`:

| type | UI |
|---|---|
| `Boolean` | переключатель |
| `Enum` | кнопки из `values.range` |
| `Integer` | слайдер `values.min…max`, `scale` — степень десятки |
| `Json` | сырые данные (цвет и т.п.) — пока не рисуется |
