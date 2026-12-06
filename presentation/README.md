# Презентация HackINHome

Инструменты для работы с Google Slides напрямую (API).

## Разовая настройка (5–10 минут)

1. Откройте <https://console.cloud.google.com> → создайте проект (или выберите существующий).
2. **APIs & Services → Library** → включите **Google Slides API** и **Google Drive API**.
3. **APIs & Services → OAuth consent screen** → тип **External** → заполните только имя приложения
   и свою почту → сохраните. На шаге **Test users** добавьте свой Google-аккаунт.
4. **APIs & Services → Credentials → Create credentials → OAuth client ID** → тип **Desktop app** →
   **Download JSON** → сохраните файл как `presentation/credentials.json` (рядом с этим README).
5. Авторизация (откроется браузер, нажмите «Разрешить»):

   ```bash
   cd presentation
   .venv/bin/python gslides.py auth
   ```

   Токен сохранится в `presentation/token.json`, второй раз браузер не понадобится.

`credentials.json` и `token.json` добавлены в `.gitignore` — в git не попадут.

## Использование

```bash
.venv/bin/python gslides.py create --title "HackINHome"   # ID и ссылка на новую презентацию
.venv/bin/python gslides.py dump <ID>                     # посмотреть слайды
.venv/bin/python gslides.py upload-image slide.png        # картинка -> Drive -> ссылка для вставки
.venv/bin/python gslides.py share <ID> --role reader      # доступ по ссылке
```
