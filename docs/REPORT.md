# Smart Life — реверс приложения, реквизиты доступа, управление с ПК

Технический отчёт. Проверено на Windows 11, Python 3.13, APK Smart Life
**7.13.6 (versionCode 889)**, пакет `com.tuya.smartlife`, сборка `international`.

Все значения ключей в этом файле **не приводятся**: они статические для данной
версии приложения и восстанавливаются из вашего собственного APK. Пароли,
токены и `localKey` сюда не попадают никогда.

> **Об инструментах.** Скрипты извлечения реквизитов из APK и каркас мобильного
> API в этот репозиторий не входят: они автоматизируют получение статических
> ключей приложения, что прямо запрещено условиями использования Tuya (см. §11).
> Приложению SmartLife PC они не нужны — рабочий путь идёт через официальный
> Cloud API (§7) и LAN (§8). Здесь описан только метод, без готового к запуску
> инструмента.

---

## 0. Кратко

| Путь | Что нужно | Что даёт | Состояние |
|---|---|---|---|
| **A. Мобильный API приложения** | clientId/secret из APK + логин | всё, что видит приложение: устройства, `localKey`, сцены | **формат восстановлен, подпись — нет** (native, см. §6) |
| **B. Официальный Cloud API** | бесплатный проект на developer.tuya.com | устройства, `localKey`, спецификации DP, сцены | **работает** |
| **C. LAN-протокол (порт 6668)** | `deviceId` + `localKey` | мгновенное управление без облака | **работает** (3.1–3.4) |

Приложение на ПК собрано на **B + C**: облако один раз отдаёт список устройств
и ключи, дальше управление идёт по локальной сети, сцены — через облако
(они физически исполняются на сервере).

Реквизиты приложения, добытые из APK (§3):

```
clientId (appkey)  <appkey>
secret             <secret>
ttid               smartlife
```

Конкретные значения — только локально, из вашего собственного APK.

---

## 1. Что за приложение

Smart Life — потребительское приложение Tuya поверх SDK `com.thingclips.*`
(внутреннее имя Tuya — Thing). Внутри один большой APK-бандл:

```
SmartLife-latest.apk                 (206 MB, split-бандл)
├── com.tuya.smartlife.apk           (154 MB, база: 12 dex, resources.arsc, assets)
├── config.arm64_v8a.apk             (51 MB, 113 .so)
└── config.xxhdpi.apk                (1.2 MB, ресурсы плотности)
```

SHA-256 бандла: `060D15FAA1FE788A4DC4D79F83CDE15076A1BF3D8C7C3A4501720A145D13F14F`.

Декомпиляция: jadx 1.5.7, `--no-res`, ~90 000 java-файлов, 451 ошибка
(нормально для обфусцированного приложения).

---

## 2. Как устроен доступ

Приложение ходит в **мобильный API Tuya** — не в тот openapi, что описан в
документации для разработчиков, а во внутренний, «как у телефона»:

```
POST https://a1-eu.lifeaiot.com/api.json
Content-Type: application/x-www-form-urlencoded

a=thing.m.user.email.password.login
&v=1.0
&clientId=<appkey>
&os=Android&appVersion=7.13.6&lang=en&ttid=smartlife
&deviceId=<android id>&et=3&requestId=<uuid>&time=<unix>
&postData={"countryCode":"44","email":"…","passwd":"<md5>","group":"{\"group\": 1}"}
&sign=<подпись>
```

Ключевое: **имя метода передаётся параметром `a`**, тело — JSON-строкой в
`postData`, путь всегда `/api.json`. Никаких `/v1.0/...`.

---

## 3. Реквизиты доступа

Лежат в сгенерированном классе `com/thingclips/sample/BuildConfig.java`
(в dex — `classes9.dex`):

```java
public static final String APPLICATION_ID      = "com.tuya.smartlife";
public static final String FLAVOR              = "international";
public static final String THING_SMART_APPKEY  = "<appkey>";
public static final String THING_SMART_SECRET  = "<secret>";
public static final String THING_SMART_TTID    = "smartlife";
public static final int    VERSION_CODE        = 889;
public static final String VERSION_NAME        = "7.13.6";
```

Рядом, в `com/smart/app/ThingNGConfig.java`, лежит вторая пара ключей —
«app encrypt» (используется слоем шифрования полезной нагрузки, `appId = 19`):

```
appEncryptKeyProdV2      <key>
appEncryptSecretProdV2   <secret>
appEncryptKeyCvProdV2    <key>      (китайская сборка)
appEncryptSecretCvProdV2 <secret>
```

Это и есть «реквизиты доступа» в смысле FIMI-реверса: статические ключи
приложения, а не учётка пользователя. Значения здесь не публикуются — это
единственная часть отчёта, которая остаётся локальной.

---

## 4. Карта регионов и хосты

Хосты не захардкожены в коде — они лежат в `assets/thing_domains_v1/regions`
в зашифрованном виде. Формат (`DomainHelper.parseDomainsConfig`):

```
file = base64( key[32] || iv[16] || AES-CTR-128(payload) )
```

Ключ хранится **в том же файле** — то есть это не защита, а упаковка.
Расшифровка — 10 строк на Python.

Результат:

| Регион | mobile API | MQTT | Fusion |
|---|---|---|---|
| **EU** (по умолчанию) | `https://a1-eu.lifeaiot.com` | `m1-eu.lifeaiot.com` | `https://apigw-eu.iotbing.com` |
| IN | `https://a1-in.lifeaiot.com` | `m1-in.lifeaiot.com` | — |
| AZ (Americas) | `https://a1-us.lifeaiot.com` | `m1-us.lifeaiot.com` | — |
| RU | `https://a1.iot334.com` | — | — |

Полный путь запроса собирается в `ApiUrlProvider.getMobileApiUrl()`:
`mobileApiUrl + "/api.json"`. На этом этапе легко ошибиться — запрос на `/`
возвращает `200` с пустым телом, что выглядит как «сервер промолчал».

---

## 5. Подпись запроса — что восстановлено

`com/thingclips/sdk/network/ThingApiSignManager.java`:

```java
List<String> ALLOWED = [a, v, lat, lon, lang, deviceId, appVersion, ttid, h5,
                        h5Token, os, clientId, postData, time, requestId, et,
                        n4h5, sid, chKey, sp];

String signString(Map<String,String> p) {
    sort keys;
    for (k : keys)
        if (ALLOWED.contains(k) && !empty(p[k])) {
            if (k.equals("postData")) p[k] = postDataMD5Hex(p[k]);
            s += (s.isEmpty() ? "" : "||") + k + "=" + p[k];
        }
    return s;                       // разделитель — "||", не "&"
}
```

`postDataMD5Hex` = `swapSignString(md5_hex(postData))`, где `swapSignString`
переставляет четверти хеша:

```
md5 = h[0:8] h[8:16] h[16:24] h[24:32]
sign-значение = h[8:16] + h[0:8] + h[24:32] + h[16:24]
```

Дальше `generateSignatureSdk` вызывает `dqdbbqp.bdpdqbp(str)`, а тот —
в native:

```java
ThingNetworkSecurity.doCommandNative(context, /*cmd=*/1, str.getBytes(), null, mD)
```

**Проверено на живом сервере** (запросы без учётки, только формат):

| Запрос | Ответ сервера |
|---|---|
| `/` вместо `/api.json` | `200`, пустое тело |
| `/api.json`, без `sign` | `SING_VALIDATE_FALED` |
| `/api.json`, без `et` | `SING_VALIDATE_FALED_4` |
| `/api.json`, `HMAC-SHA256(secret, signString).upper()` | `SING_VALIDATE_FALED` |
| неизвестный `a` | `API_OR_API_VERSION_WRONG` |

То есть **формат запроса верный** (сервер доходит до валидации подписи и до
диспетчера методов), а вот алгоритм подписи — нет.

---

## 6. Почему подпись не воспроизводится (и что внутри)

Подпись считается в `lib/arm64-v8a/libthing_security.so` (200 КБ, mbedtls
внутри, символы срезаны).

Что удалось вытащить статически:

1. `JNICLibrary` регистрирует методы не через `Java_*`, а через
   `RegisterNatives`. Таблица `JNINativeMethod` лежит в `.data` по `0x3a9e8`:

   | имя | fn |
   |---|---|
   | `doCommandNative` | `0x148d8` |
   | `encryptPostData` | `0x15bf8` |
   | `genKey` | `0x16120` |
   | `getChKey` | `0x16a00` |

2. `doCommandNative` диспетчеризует по номеру команды (`cmp w24,#1` → `0x14ea0`).

3. Ветка команды 1 вызывает функцию `0x1455c`, а та:

   ```
   AssetManager.getAssets()
   AAssetManager_open(..., "t_s.bmp" | "t_s_daily.bmp")
   AAsset_getLength / AAsset_read / AAsset_close
   read_keys_from_content(...)
   usleep(...)
   ```

   То есть **ключ подписи берётся не из `appSecret`**, а из
   зашифрованного ресурса-картинки:

   | файл | размер | содержимое |
   |---|---|---|
   | `assets/t_s.bmp` | 22 554 B | BMP 100×75×24, «пиксели» — таблица ключей |
   | `assets/fixed_key.bmp` | 22 554 B | то же, резервный набор |

   Обе картинки — высокоэнтропийный мусор без видимой структуры: ключи
   разложены по пикселям и разбираются `read_keys_from_content`.

**Вывод.** Подпись намеренно вынесена в native и отвязана от `appSecret`.
Точное воспроизведение = либо эмуляция ARM64-функции (Unicorn/QEMU) вместе с
разбором BMP, либо запуск оригинального `.so` на Android. Это отдельный
проект, и в этот репозиторий он не входит: рабочий каркас запроса (достаточно
подставить `sign_fn`) держится локально, вне публичного кода.

Побочный вывод, полезный сам по себе: **`clientId`/`secret` из APK не дают
доступа к аккаунту без этой подписи**. Так что «слить» чужой аккаунт по
украденному APK нельзя — что, вероятно, и было целью.

---

## 7. Что работает: официальный Cloud API

Штатный путь, тот же, что у Home Assistant и TinyTuya. Бесплатный проект на
`developer.tuya.com` → Cloud → Smart Home, привязка аккаунта Smart Life
QR-кодом, на выходе Access ID / Access Secret.

Подпись (документирована, реализована в `tools/tuya_cloud.py`):

```
token:     sign = HMAC-SHA256(client_id + t + stringToSign, secret)
business:  sign = HMAC-SHA256(client_id + access_token + t + nonce + stringToSign, secret)
stringToSign = METHOD \n sha256(body) \n\n path_with_query
```

Используемые ручки:

| Что | Запрос |
|---|---|
| список устройств (+`local_key`) | `GET /v1.0/iot-01/associated-users/devices?size=50` |
| спецификация DP | `GET /v1.0/devices/{id}/specifications` |
| статус | `GET /v1.0/devices/{id}/status` |
| команды | `POST /v1.0/devices/{id}/commands` |
| сцены | `GET /v1.0/iot-03/scenes` |
| запуск сцены | `POST /v1.0/iot-03/scenes/{scene_id}/trigger` |

`specifications` — важная часть: она отдаёт `dp_id` рядом с `code`, что даёт
однозначное соответствие «человеческое имя ↔ номер DP» и позволяет управлять
устройством и по облаку (по `code`), и по LAN (по `dp_id`).

**Грабли:** `dp_id` есть только в **v1.1** — `/v1.1/devices/{id}/specifications`.
В v1.0 (`/v1.0/...`) и в `/v1.0/iot-03/devices/{id}/specification` приходят
лишь `code`, `type` и `values`. Без `dp_id` не собрать ни LAN-команду, ни
показания датчика: локальный протокол оперирует номерами DP, а облако — кодами.

---

## 8. LAN-протокол (порт 6668)

Реализован в `tools/tuya_local.py`. Кадр:

```
00 00 55 AA | seq u32 | cmd u32 | len u32 | payload | crc32 u32 | 00 00 AA 55
len = len(payload) + 8
```

Шифрование: **AES-128-ECB**, ключ = `localKey` (16 символов), PKCS#7.
Версии:

| Версия | Как шифруется payload |
|---|---|
| 3.1 | `AES(payload)`; для `CONTROL` — префикс `3.1` + `md5("data="+enc+"\|\|lpv=3.1\|\|"+key)[8:24]` |
| 3.2 / 3.3 | `"3.3"` + 12 нулей + `AES(payload)` |
| 3.4 | `AES("3.4" + 12 нулей + payload)` |
| 3.5 | AES-GCM + HMAC, другой фрейминг — **не реализовано** |

Команды: `7` CONTROL, `10` DP_QUERY, `13` CONTROL_NEW (3.4+), `16` DP_QUERY_NEW,
`18` UPDATEDPS.

Обнаружение устройств — отдельная история, на которой легко потерять время.
Старые прошивки (3.1) отвечают на широковещательный пакет по портам
**6666/6667**, а современные (3.3+) слушают **только порт 7000** и ждут кадр
формата `6699`, зашифрованный AES-GCM общим ключом
`md5("yGAdlopoPVldABfn")`:

```
header 18 Б: 00006699 | 0 u16 | seq | cmd=0x25 (REQ_DEVINFO) | len
payload:     {"from":"app","ip":"<локальный IP>"}
далее:       IV(12) | AES-GCM(ct) | tag(16) | 00009966
AAD = header[4:]
```

Если слать только «старый» пакет — в обычной квартире не найдётся **ничего**,
хотя устройства в сети есть. В приложении этот шаг отдан `tinytuya`
(`deviceScan`), потому что там уже учтены все версии прошивок и перебор
интерфейсов; в `tuya_local.py` есть и собственная реализация на случай, если
библиотеки нет.

---

## 9. Сцены

Сцена («Tap-to-Run») — это **облачный** объект: приложение отправляет
`thing.m.scene.execute`, сервер рассылает команды устройствам. Локального
аналога нет (кроме `SCENE_EXECUTE` = cmd 17, который работает только для
сцен, сохранённых в самом устройстве — у Wi-Fi-устройств Tuya такого нет).

Поэтому в приложении сцены идут через Cloud API, а устройства — по LAN.
Это не компромисс, а единственно верная схема.

---

## 10. Что уже сделано другими

| Проект | Что делает | Почему не подошёл |
|---|---|---|
| **jasonacox/tinytuya** | Python, LAN 3.1–3.5 + Cloud API, `wizard` тянет ключи | отличная библиотека, но это SDK, а не приложение; сцен нет |
| **make-all/tuya-local**, **rospogrigio/localtuya** | интеграции Home Assistant | привязаны к HA, не отдельное приложение |
| **tuya/tuya-smart-control-cli** | официальный CLI поверх Enduser API | нужен cloud-проект; сцен нет |
| **unparagoned/cloudtuya**, **shellcatt/tuya-smartlife-api-\***, **ndg63276/smartlife** | логин по email/паролю через `px1.tuya{region}.com/homeassistant/auth.do` | **мертвы**: Tuya отключила «HA skill» API ~2021, `auth.do` больше не отвечает |
| **codetheweb/tuyapi** | Node, локальный протокол | облачная часть удалена, только LAN |

Итого: «уже сделано» — да, но либо это библиотеки без UI, либо мёртвые
эндпоинты. Живого десктопного приложения с устройствами **и** сценами нет.

---

## 11. Ограничения и правовая рамка

- Всё делалось на **своём** аккаунте и **своих** устройствах.
- `localKey` — секрет уровня устройства: получив его и доступ в сеть, можно
  управлять устройством в обход облака. Не публикуйте `devices.json`.
- Мобильный API — внутренний, недокументированный; Tuya меняет его без
  предупреждения. Официальный Cloud API стабильнее и это единственный путь,
  который не сломается от очередного релиза приложения.
- Реверс для совместимости со своим оборудованием — легально в большинстве
  юрисдикций (ст. 1280 ГК РФ, ст. 6 Директивы ЕС 2009/24). Условия
  использования Tuya реверс запрещают, но это договор, а не закон.
- Статические ключи приложения в репозитории **не публикуются**, и готовых
  инструментов для их извлечения в нём тоже нет: их распространение запрещено
  условиями Tuya, а для работы приложения они не нужны (нужен свой
  Cloud-проект). Этот отчёт описывает метод, но не поставляет его в виде
  запускаемого кода.

---

## 12. Как повторить

```bash
# 1. облако: список устройств, ключи, сцены
set TUYA_ACCESS_ID=... & set TUYA_ACCESS_SECRET=...
python tools/tuya_cloud.py

# 2. LAN: найти устройства, прочитать DP
python tools/tuya_local.py --discover
python tools/tuya_local.py --id <id> --ip 192.168.1.31 --key <localKey> --status

# 3. приложение
python run.py
```

Шаги 1–3 покрывают всё, что нужно приложению. Реквизиты из APK для этого не
требуются.
