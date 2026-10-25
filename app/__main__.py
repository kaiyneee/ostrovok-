"""Local launcher with an optional hidden, in-memory API key prompt."""

import argparse
import getpass
import os


def main():
    parser = argparse.ArgumentParser(description="Штурман: локальное виртуальное турагентство")
    parser.add_argument("--ask-key", action="store_true", help="Скрыто запросить ключ; не сохранять на диск")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--reload", action="store_true", help="Перезапускать сервер при изменении Python-кода")
    args = parser.parse_args()
    if args.ask_key:
        os.environ["LLM_API_KEY"] = getpass.getpass("OpenRouter API key (hidden): ")
    import uvicorn
    uvicorn.run("app.main:app", host=args.host, port=args.port, reload=args.reload,
                reload_dirs=["app"] if args.reload else None)


if __name__ == "__main__":
    main()
