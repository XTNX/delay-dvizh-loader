"""Запуск приложения (используется и для сборки EXE)."""

import sys

from cloud_downloader.app.main import main

if __name__ == "__main__":
    sys.exit(main())
