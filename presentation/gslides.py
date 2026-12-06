#!/usr/bin/env python3
"""Работа с Google Slides из консоли.

Первый запуск — авторизация в браузере (one-time):
    .venv/bin/python gslides.py auth
    # требует presentation/credentials.json из Google Cloud Console

Дальше:
    .venv/bin/python gslides.py create --title "HackINHome"   # новая презентация
    .venv/bin/python gslides.py dump ID                       # что внутри
"""
import argparse
import json
import pathlib
import sys

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

HERE = pathlib.Path(__file__).resolve().parent
CREDENTIALS = HERE / "credentials.json"
TOKEN = HERE / "token.json"

# presentations: чтение/правка слайдов; drive: создание файлов и загрузка картинок
SCOPES = [
    "https://www.googleapis.com/auth/presentations",
    "https://www.googleapis.com/auth/drive",
]


def get_credentials() -> Credentials:
    creds = None
    if TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        if not CREDENTIALS.exists():
            sys.exit(
                "Нет presentation/credentials.json — скачайте OAuth client "
                "(Desktop app) из Google Cloud Console и положите сюда."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS), SCOPES)
        creds = flow.run_local_server(port=0)
        TOKEN.write_text(creds.to_json(), encoding="utf-8")
    return creds


def services():
    creds = get_credentials()
    slides = build("slides", "v1", credentials=creds)
    drive = build("drive", "v3", credentials=creds)
    return slides, drive


def cmd_auth(_args) -> None:
    slides, drive = services()
    about = drive.about().get(fields="user(displayName,emailAddress)").execute()
    print(f"Авторизовано: {about['user'].get('displayName')} <{about['user'].get('emailAddress')}>")


def cmd_create(args) -> None:
    _, drive = services()
    meta = {
        "name": args.title,
        "mimeType": "application/vnd.google-apps.presentation",
    }
    if args.folder:
        meta["parents"] = [args.folder]
    file = drive.files().create(body=meta, fields="id,name,webViewLink").execute()
    print(json.dumps(file, ensure_ascii=False, indent=2))
    print("Ссылка:", file.get("webViewLink"))
    print("ID:", file.get("id"))


def cmd_dump(args) -> None:
    slides, _ = services()
    deck = slides.presentations().get(presentationId=args.id).execute()
    print("Title:", deck.get("title"))
    for index, slide in enumerate(deck.get("slides", [])):
        print(f"\n— слайд {index} ({slide['objectId']})")
        for shape in slide.get("pageElements", []):
            kind = shape.get("shape", {}).get("shapeType", shape.get("type"))
            text = ""
            tf = shape.get("shape", {}).get("text")
            if tf:
                text = "".join(
                    elem.get("textRun", {}).get("content", "")
                    for elem in tf.get("textElements", [])
                ).strip()
            print(f"  {shape['objectId']}: {kind}" + (f" | {text[:80]}" if text else ""))


def cmd_share(args) -> None:
    _, drive = services()
    perm = {"type": "anyone", "role": args.role}
    drive.permissions().create(fileId=args.id, body=perm).execute()
    print("Доступ «по ссылке», роль:", args.role)


def cmd_upload_image(args) -> None:
    """Загружает картинку на Drive и открывает доступ по ссылке (для вставки в слайды)."""
    _, drive = services()
    media = MediaFileUpload(args.path, resumable=True)
    file = (
        drive.files()
        .create(
            body={"name": pathlib.Path(args.path).name},
            media_body=media,
            fields="id",
        )
        .execute()
    )
    drive.permissions().create(fileId=file["id"], body={"type": "anyone", "role": "reader"}).execute()
    print(json.dumps(file, ensure_ascii=False))
    print("URL для Slides:", f"https://drive.google.com/uc?export=view&id={file['id']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("auth", help="авторизация в браузере (one-time)").set_defaults(func=cmd_auth)

    p = sub.add_parser("create", help="создать пустую презентацию")
    p.add_argument("--title", default="Презентация")
    p.add_argument("--folder", help="ID папки Drive")
    p.set_defaults(func=cmd_create)

    p = sub.add_parser("dump", help="показать слайды презентации")
    p.add_argument("id")
    p.set_defaults(func=cmd_dump)

    p = sub.add_parser("share", help="доступ по ссылке")
    p.add_argument("id")
    p.add_argument("--role", default="reader", choices=["reader", "writer"])
    p.set_defaults(func=cmd_share)

    p = sub.add_parser("upload-image", help="картинка -> Drive -> публичная ссылка")
    p.add_argument("path")
    p.set_defaults(func=cmd_upload_image)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
