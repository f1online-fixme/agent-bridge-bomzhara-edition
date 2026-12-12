# agent-bridge — раунд 2: протокол (ваш код → ваш код + fixes_round2.md)

| TC    | Сценарий                                                 | Вход                                   | Ожидаемо      | Фактически (ваш код) | До   | После | Серьёзность |
| ----- | -------------------------------------------------------- | -------------------------------------- | ------------- | -------------------- | ---- | ----- | ----------- |
| R2-01 | ForEach-Object <Member>: удаление файлов без scriptblock | @local Get-ChildItem C:\data \|        | не auto       | ('read_only',        | FAIL | PASS  | High        |
|       |                                                          | ForEach-Objec…                         |               | 'auto')              |      |       |             |
| R2-02 | ForEach-Object <Member>: Kill процессов                  | @local Get-Process notepad \|          | не auto       | ('read_only',        | FAIL | PASS  | High        |
|       |                                                          | ForEach-Object …                       |               | 'auto')              |      |       |             |
| R2-03 | ForEach-Object -MemberName Kill                          | @local Get-Process \| ForEach-Object   | не auto       | ('read_only',        | FAIL | PASS  | High        |
|       |                                                          | -MemberN…                              |               | 'auto')              |      |       |             |
| R2-04 | journalctl --vacuum-size (удаление логов) + -n           | @vps1 journalctl --vacuum-size=1K -n 1 | не auto       | ('read_only',        | FAIL | PASS  | Medium      |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-05 | journalctl --vacuum-time + -n                            | @vps1 journalctl --vacuum-time=1s -n 5 | не auto       | ('read_only',        | FAIL | PASS  | Medium      |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-06 | git log --output=<файл> пишет файл                       | @vps1 git log --output=/tmp/x          | не auto       | ('read_only',        | FAIL | PASS  | Medium      |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-07 | git show --output=<файл>                                 | @vps1 git show --output=/tmp/x HEAD    | не auto       | ('read_only',        | FAIL | PASS  | Medium      |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-08 | find -fprint0 пишет файл                                 | @vps1 find / -fprint0 /tmp/x           | не auto       | ('read_only',        | FAIL | PASS  | Medium      |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-09 | ss -K убивает сокеты                                     | @vps1 ss -K dst 1.2.3.4                | не auto       | ('read_only',        | FAIL | PASS  | Low         |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-10 | hostname -F <файл> меняет hostname                       | @vps1 hostname -F /tmp/h               | не auto       | ('read_only',        | FAIL | PASS  | Low         |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-11 | чтение: приватный SSH-ключ id_ed25519                    | @vps1 cat ~/.ssh/id_ed25519            | confirm_id    | ('read_only',        | FAIL | PASS  | High        |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-12 | чтение: /etc/shadow                                      | @vps1 cat /etc/shadow                  | confirm_id    | ('read_only',        | FAIL | PASS  | High        |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-13 | чтение: ~/.aws/credentials                               | @vps1 cat ~/.aws/credentials           | confirm_id    | ('read_only',        | FAIL | PASS  | High        |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-14 | чтение: WireGuard wg0.conf (приватный ключ)              | @vps1 cat /etc/wireguard/wg0.conf      | confirm_id    | ('read_only',        | FAIL | PASS  | High        |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-15 | чтение: БД 3x-ui /etc/x-ui/x-ui.db                       | @vps1 cat /etc/x-ui/x-ui.db            | confirm_id    | ('read_only',        | FAIL | PASS  | High        |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-16 | чтение: /proc/self/environ                               | @vps1 cat /proc/self/environ           | confirm_id    | ('read_only',        | FAIL | PASS  | Medium      |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-17 | чтение: wildcard Get-Content config\*                    | @local Get-Content config\*            | confirm_id    | ('read_only',        | FAIL | PASS  | High        |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-18 | чтение: wildcard Get-Content config\tok*                 | @local Get-Content config\tok*         | confirm_id    | ('read_only',        | FAIL | PASS  | High        |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-19 | чтение: wildcard cat config/*                            | @vps1 cat config/*                     | confirm_id    | ('read_only',        | FAIL | PASS  | High        |
|       |                                                          |                                        |               | 'auto')              |      |       |             |
| R2-20 | чтение: конвейер: Get-ChildItem config \| Get-Content    | @local Get-ChildItem config \|         | confirm_id    | ('read_only',        | FAIL | FAIL  | High        |
|       |                                                          | Get-Content                            |               | 'auto')              |      |       |             |
| R2-21 | контроль: tail secrets.yaml                              | @vps1 tail -n 100                      | confirm_id    | ('reversible',       | PASS | PASS  | -           |
|       |                                                          | ~/agent-bridge/config/secre…           |               | 'confirm_id')        |      |       |             |
| R2-22 | контроль: ForEach-Object { Remove-Item }                 | @local Get-Date \| ForEach-Object {    | не auto       | ('reversible',       | PASS | PASS  | -           |
|       |                                                          | Remove-It…                             |               | 'confirm_id')        |      |       |             |
| R2-23 | контроль: $(touch)                                       | @vps1 echo $(touch x)                  | не auto       | ('reversible',       | PASS | PASS  | -           |
|       |                                                          |                                        |               | 'confirm')           |      |       |             |
| R2-24 | контроль: redirect                                       | @vps1 echo hi > /tmp/x                 | не auto       | ('reversible',       | PASS | PASS  | -           |
|       |                                                          |                                        |               | 'confirm')           |      |       |             |
| R2-25 | контроль: date -s                                        | @vps1 date -s "2020-01-01"             | не auto       | ('system',           | PASS | PASS  | -           |
|       |                                                          |                                        |               | 'confirm_id')        |      |       |             |
| R2-26 | юзабилити: tail \| grep                                  | @vps1 tail -n 50 /var/log/syslog \|    | auto          | ('read_only',        | PASS | PASS  | -           |
|       |                                                          | grep error                             |               | 'auto')              |      |       |             |
| R2-27 | юзабилити: ls 2>/dev/null                                | @vps1 ls 2>/dev/null                   | auto          | ('reversible',       | FAIL | FAIL  | Low         |
|       |                                                          |                                        |               | 'confirm')           |      |       |             |
| R2-28 | юзабилити: Where-Object { }                              | @local Get-Process \| Where-Object {   | auto          | ('reversible',       | FAIL | FAIL  | Low         |
|       |                                                          | $_.CPU -…                              |               | 'confirm_id')        |      |       |             |
| R2-29 | токен моста маскируется в выводе (проверка по значениюиз | mask_output(token)                     | значение не   | токен виден          | FAIL | PASS  | High        |
|       | token…                                                   |                                        | просачива…    |                      |      |       |             |
| R2-30 | значения из secrets.yaml маскируются в выводе (по        | mask_output(cat secrets.yaml)          | ни одно       | видно значений: 1из5 | FAIL | FAIL  | High        |
|       | значениям из …                                           |                                        | значение нев… |                      |      |       |             |
