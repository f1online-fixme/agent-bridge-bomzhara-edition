CLAUDE - ПЕРЕВОД EXTENSION ИЗ DEVELOPER MODE В CRX


Разобрался с деталями — рабочий бесплатный вариант есть, но у него другая цена: не деньги, а скорость итерации. Публикация в Chrome Web Store (даже приватная, по прямой ссылке, без поиска) всё равно требует одноразовый взнос $5 за аккаунт разработчика — актуально и на сегодня, проверил. Раз нужно без оплат — единственный путь на Windows — self-host через политику Chrome (реестр), это официально задокументированный, легальный и полностью бесплатный механизм, просто предназначен для «управляемых» инсталляций, а не для Chrome Web Store.

## Что теряется при переходе с Developer Mode

Сейчас правка = сохранил файл → `chrome://extensions` → кнопка обновить. После перехода правка = пересобрать `.crx` → поднять номер версии → Chrome подхватит на следующей проверке (либо жмёшь «Обновить» руками — она по-прежнему работает и для политикой поставленных расширений). Плюс: принудительно поставленное расширение **нельзя** штатно выключить/удалить через интерфейс — только сняв политику в реестре. Раз ты, кажется, входишь в фазу «работает, дорабатываю по мелочи», а не «переписываю каждые 10 минут» — это разумный момент для перехода, но учти это заранее.

## Разовая подготовка

### 1. Сгенерировать ключ и получить `.crx` (один раз)
`chrome://extensions` → Developer mode → **Pack extension** → путь к папке `extension\` → Pack. Рядом с папкой появятся `extension.crx` и `extension.pem`. **`.pem` — это твой приватный ключ, храни отдельно и не теряй**: именно он определяет ID расширения, и без него при пересборке получится уже другое расширение с нуля.

### 2. Узнать ID расширения и ключ для манифеста

Проще всего — маленьким python-скриптом в твоём же venv (нужен пакет `cryptography`, если его ещё нет: `pip install cryptography`):

```python
# extid.py
import base64, hashlib, sys
from cryptography.hazmat.primitives import serialization

with open(sys.argv[1], "rb") as f:
    priv = serialization.load_pem_private_key(f.read(), password=None)

pub_der = priv.public_key().public_bytes(
    encoding=serialization.Encoding.DER,
    format=serialization.PublicFormat.SubjectPublicKeyInfo,
)
digest = hashlib.sha256(pub_der).digest()
ext_id = "".join(chr(ord("a") + (b >> 4)) + chr(ord("a") + (b & 0xF)) for b in digest[:16])

print("Extension ID:", ext_id)
print("manifest 'key':", base64.b64encode(pub_der).decode())
```
```powershell
python extid.py extension.pem
```
Выведет ID (например, `abcdefghijklmnopqrstuvwxabcdefg`) и строку для поля `key`.

### 3. Зафиксировать ID в манифесте (необязательно, но удобно)

`extension\manifest.json` — добавить строку (ID совпадёт что при загрузке через Developer Mode, что у собранного `.crx` — не обязательно для самой политики, но удобно, если захочешь параллельно тестировать в dev mode тем же расширением/тем же ID):
```json
"key": "ВСТАВЬ_СТРОКУ_ИЗ_ШАГА_2",
```

### 4. Отдать `.crx` и `update.xml` через уже работающий сервер моста

`server\main.py` — перед финальным `app.mount("/", ...)` добавить новую строку:

Было:
```python
app.mount("/", StaticFiles(directory=ROOT / "server" / "ui" / "static", html=True), name="static")
```
Стало:
```python
app.mount("/ext-dist", StaticFiles(directory=ROOT / "extension_dist"), name="ext_dist")
app.mount("/", StaticFiles(directory=ROOT / "server" / "ui" / "static", html=True), name="static")
```
(порядок важен — этот тест уже в вашем наборе проверяет, что catch-all-маунт идёт последним; новый добавлен строго перед ним).

Создать папку `extension_dist\` в корне проекта, положить туда `extension.crx` (скопировать из шага 1) и новый файл `extension_dist\update.xml`:
```xml
<?xml version='1.0' encoding='UTF-8'?>
<gupdate xmlns='http://www.google.com/update2/response' protocol='2.0'>
  <app appid='ВСТАВЬ_ID_ИЗ_ШАГА_2'>
    <updatecheck codebase='http://127.0.0.1:8765/ext-dist/extension.crx' version='0.7.0' />
  </app>
</gupdate>
```
`version` должен ТОЧНО совпадать с `"version"` в `extension\manifest.json` на момент сборки этого `.crx` — иначе Chrome решит, что обновлять нечего.

### 5. Политика — реестр (PowerShell от имени администратора)
```powershell
New-Item -Path "HKLM:\SOFTWARE\Policies\Google\Chrome\ExtensionInstallForcelist" -Force | Out-Null
New-ItemProperty -Path "HKLM:\SOFTWARE\Policies\Google\Chrome\ExtensionInstallForcelist" `
  -Name "1" -Value "ВСТАВЬ_ID_ИЗ_ШАГА_2;http://127.0.0.1:8765/ext-dist/update.xml" `
  -PropertyType String -Force
```
Перезапустить Chrome полностью (закрыть все окна, не просто вкладку). Расширение появится само, без баннеров «режим разработчика», без ручной установки.

Удали старую версию из Developer Mode (`chrome://extensions` → Remove на unpacked-варианте), чтобы не было двух одинаковых расширений одновременно.

## Обновление после правок кода

Одна команда пересобирает `.crx` тем же ключом:
```powershell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" `
  --pack-extension="C:\my-projects\agent-bridge\extension" `
  --pack-extension-key="путь\до\extension.pem"
```
Дальше: поднять `version` в `extension\manifest.json` **и** в `extension_dist\update.xml` на одно и то же значение, скопировать свежий `.crx` в `extension_dist\`, перезапустить сервер моста (или просто дождаться, пока он перечитает файл — правки статики он видит сразу, без рестарта) — и нажать «Обновить» на `chrome://extensions` (работает и для force-installed) вместо ожидания автопроверки.

Если захочешь — могу собрать это в один `.ps1`-скрипт, который делает пересборку+подъём версии одной командой.