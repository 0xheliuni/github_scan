"""Loopback launcher. Pass --demo to use the isolated sample workspace."""

import argparse
import os
from threading import Thread

import django
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from waitress import serve


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--port", type=int, default=8076)
    args = parser.parse_args()
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    os.environ["DEMO_MODE"] = "1" if args.demo else "0"
    django.setup()
    call_command("migrate", interactive=False, verbosity=0)
    if args.demo:
        call_command("seed_demo")
    app = get_wsgi_application()
    Thread(target=call_command, args=("run_sync_worker",), daemon=True).start()
    print(f"RepoAtlas  http://127.0.0.1:{args.port}/", flush=True)
    serve(app, host="127.0.0.1", port=args.port, threads=6)


if __name__ == "__main__":
    main()
