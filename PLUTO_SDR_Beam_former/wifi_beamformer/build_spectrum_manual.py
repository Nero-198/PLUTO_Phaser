"""Render the system manual next to its Markdown source."""
from pathlib import Path
from spectrum_report import markdown_fragment


def main():
    root = Path(__file__).resolve().parent
    body = markdown_fragment((root/'SPECTRUM_SYSTEM.md').read_text(encoding='utf-8'))
    page = '''<!doctype html><html lang="ja"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PLUTO 方位・周波数走査システム</title><style>
body{font:16px/1.9 system-ui,sans-serif;margin:0;background:#edf2f7;color:#172b42}
main{max-width:1000px;margin:32px auto;background:white;padding:36px;border-radius:12px}
h2{font-size:25px;border-bottom:2px solid #dce5ee;padding-bottom:12px;margin-top:36px}
h2:first-child{margin-top:0;font-size:30px}a{color:#125d91;overflow-wrap:anywhere}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#172b42;color:#e9f1f7;padding:20px;border-radius:8px;font:14px/1.8 Consolas,monospace}
code{font-size:14px;overflow-wrap:anywhere}li{margin:8px 0}
@media(max-width:720px){main{margin:12px;padding:20px}h2{font-size:22px}}
</style><main>'''+body+'</main></html>'
    (root/'SPECTRUM_SYSTEM.html').write_text(page, encoding='utf-8')


if __name__ == '__main__':
    main()
