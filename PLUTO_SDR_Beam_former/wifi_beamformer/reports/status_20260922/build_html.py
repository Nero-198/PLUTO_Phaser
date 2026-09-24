"""Build the local report from its deliberately limited Markdown subset."""
import base64
import html
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent


def inline(s):
    s = html.escape(s)
    s = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'<a href="\2">\1</a>', s)
    return re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', s)


def build():
    lines=(ROOT/'STATUS.md').read_text(encoding='utf-8').splitlines()
    blocks=[]; nav=[]; i=0
    while i<len(lines):
        line=lines[i]
        if not line.strip(): i+=1;continue
        if line.startswith('```'):
            code=[];i+=1
            while i<len(lines) and not lines[i].startswith('```'):code.append(lines[i]);i+=1
            blocks.append('<pre>'+html.escape('\n'.join(code))+'</pre>');i+=1;continue
        if line.startswith('# '):blocks.append('<h1>'+inline(line[2:])+'</h1>');i+=1;continue
        if line.startswith('## '):
            anchor=f'section-{len(nav)+1}';title=line[3:];nav.append((anchor,title))
            blocks.append(f'<h2 id="{anchor}">{inline(title)}</h2>');i+=1;continue
        if line.startswith('|'):
            rows=[]
            while i<len(lines) and lines[i].startswith('|'):
                cells=[x.strip() for x in lines[i].strip('|').split('|')]
                if not all(re.fullmatch(r'[:\- ]+',x) for x in cells):rows.append(cells)
                i+=1
            table='<div class="table-wrap"><table><thead><tr>'+''.join('<th scope="col">'+inline(x)+'</th>' for x in rows[0])+'</tr></thead><tbody>'
            table+=''.join('<tr>'+''.join('<td>'+inline(x)+'</td>' for x in r)+'</tr>' for r in rows[1:])
            blocks.append(table+'</tbody></table></div>');continue
        if line.startswith('!['):
            match=re.fullmatch(r'!\[(.*?)\]\((.*?)\)',line);alt,src=match.groups()
            data=base64.b64encode((ROOT/src).read_bytes()).decode('ascii')
            blocks.append(f'<figure><img src="data:image/png;base64,{data}" alt="{html.escape(alt,quote=True)}"><figcaption>{html.escape(alt)}</figcaption></figure>');i+=1;continue
        if line.startswith('- ') or re.match(r'^\d+\. ',line):
            ordered=not line.startswith('- ');tag='ol' if ordered else 'ul';items=[]
            pattern=r'^\d+\. ' if ordered else r'^- '
            while i<len(lines) and re.match(pattern,lines[i]):items.append('<li>'+inline(re.sub(pattern,'',lines[i]))+'</li>');i+=1
            blocks.append(f'<{tag}>'+''.join(items)+f'</{tag}>');continue
        blocks.append('<p>'+inline(line)+'</p>');i+=1
    css='''
    :root{color-scheme:light;--ink:#172b42;--muted:#52647a;--blue:#125d91;--line:#d9e3ed}
    *{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:24px}
    body{margin:0;background:#eef3f8;color:var(--ink);font:16px/1.85 "Yu Gothic UI","Meiryo",sans-serif}
    .banner{background:#122e49;color:white;padding:32px max(24px,calc((100vw - 1100px)/2));border-bottom:5px solid #25b7b0}
    .banner b{font-size:14px;letter-spacing:.12em}.banner p{margin:5px 0 0;color:#d0e2f0}
    .layout{max-width:1180px;margin:28px auto;display:grid;grid-template-columns:235px minmax(0,1fr);gap:24px;padding:0 20px}
    aside{align-self:start;position:sticky;top:20px;font-size:13px}aside a{display:block;padding:8px 10px;border-bottom:1px solid var(--line);text-decoration:none}aside strong{display:block;padding:10px}
    main{background:white;padding:32px 38px;border:1px solid var(--line);border-radius:12px;min-width:0}
    h1{font-size:30px;line-height:1.5;margin:0 0 15px}h2{font-size:23px;margin:48px 0 18px;padding-top:18px;border-top:2px solid var(--line);line-height:1.5}
    p{margin:16px 0}main>p:first-of-type{font-size:13px;color:var(--muted)}
    #section-1+p{border-left:5px solid #13988d;background:#eaf7f5;padding:18px 20px;font-size:18px}
    a{color:var(--blue);overflow-wrap:anywhere}a:hover{text-decoration:underline}a:focus-visible{outline:3px solid #e2a635;outline-offset:3px}
    .table-wrap{overflow-x:auto;margin:20px 0}table{border-collapse:collapse;width:100%;font-size:14px;line-height:1.65}th,td{text-align:left;padding:12px;border:1px solid var(--line);vertical-align:top}th{background:#eaf1f8}tr:nth-child(even){background:#f8fafc}td strong{color:#a82b34}
    pre{overflow:auto;background:#142d43;color:#e3edf7;padding:22px;border-radius:8px;font:13px/1.9 Consolas,"Meiryo",monospace}
    figure{margin:28px 0;padding:12px;border:1px solid var(--line);border-radius:8px}img{width:100%;height:auto;display:block}figcaption{font-size:13px;color:var(--muted);padding:12px 4px 0}
    li{margin:10px 0}footer{color:var(--muted);font-size:12px;padding:28px 0;border-top:1px solid var(--line);margin-top:35px}
    @media(max-width:850px){.layout{display:block;padding:0 12px}aside{position:static;margin-bottom:20px}aside a{display:inline-block}main{padding:24px 18px}h1{font-size:25px}h2{font-size:21px}}
    @media print{body{background:white;font-size:11px}.banner,aside{display:none}.layout{display:block;margin:0;padding:0}main{border:0;padding:0}h2{break-after:avoid;margin-top:24px}figure,tr{break-inside:avoid}a{color:inherit}pre{white-space:pre-wrap;color:black;background:#eee}table{font-size:10px}}
    '''
    toc=''.join(f'<a href="#{anchor}">{html.escape(title)}</a>' for anchor,title in nav)
    output='<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>PLUTO受信ビームフォーマ｜測定状況 2026-09-22</title><style>'+css+'</style></head><body><header class="banner"><b>PLUTO / RECEIVE BEAMFORMER</b><p>測定の経緯・交換前後の比較・次の切り分け</p></header><div class="layout"><aside aria-label="目次"><strong>この説明の内容</strong>'+toc+'<a href="STATUS.md">Markdown版を開く</a></aside><main>'+''.join(blocks)+'<footer>2026-09-22の保存済み測定を整理。図はHTML内に埋め込み済み。詳細データへのリンクは元のフォルダ配置で利用できます。<br>元文書：<a href="STATUS.md">STATUS.md</a></footer></main></div></body></html>'
    (ROOT/'STATUS.html').write_text(output,encoding='utf-8')
    print(f'Wrote STATUS.html ({len(output.encode("utf-8")):,} bytes), {len(nav)} sections')


if __name__=='__main__':build()
