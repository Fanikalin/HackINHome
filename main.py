import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)  # статика раздаётся по относительному пути src/resources
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Запуск HackINHome: web-интерфейс на /files/ и API на /api/{endpoint}.",
    )
    parser.add_argument("--host", default="0.0.0.0", help="адрес привязки (по умолчанию 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="порт (по умолчанию 8000)")
    parser.add_argument(
        "--reload",
        action="store_true",
        help="автоперезапуск при изменении файлов (режим разработки)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    print(f"Веб-интерфейс: http://{args.host}:{args.port}/files/")
    print(f"API:           http://{args.host}:{args.port}/api/v1/{{upload|distribute|edit|export|messages}}")
    uvicorn.run("src:app", host=args.host, port=args.port, reload=args.reload)


if __name__ == "__main__":
    main()
