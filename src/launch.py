"""Open an existing CueDeck session or start it with browser opening enabled."""
import json
import os
import runpy
import sys
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path


def cuedeck_is_running(url):
    try:
        with urllib.request.urlopen(url + 'config', timeout=1) as response:
            config = json.load(response)
        return isinstance(config, dict) and str(config.get('title', '')).startswith('CueDeck')
    except (OSError, ValueError, urllib.error.URLError):
        return False


def main():
    raw_port = (os.environ.get('VINI_PORT') or '7861').strip() or '7861'
    try:
        port = int(raw_port)
    except ValueError:
        raise ValueError('VINI_PORT phải nằm trong khoảng 1–65535.') from None
    if not 1 <= port <= 65535:
        raise ValueError('VINI_PORT phải nằm trong khoảng 1–65535.')
    url = f'http://127.0.0.1:{port}/'
    if cuedeck_is_running(url):
        print(f'CueDeck is already running. Opening {url}')
        if not webbrowser.open(url, new=2):
            if os.name == 'nt':
                os.startfile(url)
            else:
                raise RuntimeError(f'Không mở được trình duyệt: {url}')
        return

    # Double-clicking start.bat should open the browser even if an earlier
    # terminal session disabled browser opening for a development check.
    os.environ['VINI_OPEN_BROWSER'] = '1'
    source_dir = Path(__file__).resolve().parent
    if str(source_dir) not in sys.path:
        sys.path.insert(0, str(source_dir))
    runpy.run_path(str(source_dir / 'app.py'), run_name='__main__')


if __name__ == '__main__':
    main()
