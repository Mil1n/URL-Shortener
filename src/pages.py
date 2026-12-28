"""Personal link pages. Drafts are private; publication is explicit."""
import html
import json
from urllib.parse import urlparse
from src.validation import validate_destination_url, validate_slug

def validate_page(payload):
    slug=payload.get('slug'); title=payload.get('title'); description=payload.get('description',''); links=payload.get('links',[]); published=payload.get('published',False)
    if not isinstance(slug,str) or validate_slug(slug): raise ValueError('invalid_slug')
    if not isinstance(title,str) or not title.strip() or len(title)>100: raise ValueError('invalid_title')
    if not isinstance(description,str) or len(description)>500: raise ValueError('invalid_description')
    if type(published) is not bool: raise ValueError('invalid_published')
    if not isinstance(links,list) or not 1<=len(links)<=12: raise ValueError('invalid_links')
    clean=[]
    for link in links:
        if not isinstance(link,dict) or not isinstance(link.get('label'),str) or not link['label'].strip() or len(link['label'])>80:
            raise ValueError('invalid_label')
        url=link.get('url')
        if not isinstance(url,str) or validate_destination_url(url): raise ValueError('invalid_url')
        clean.append({'label':link['label'].strip(),'url':url})
    return slug,title.strip(),description.strip(),json.dumps(clean,ensure_ascii=False),int(published)

def page_payload(row):
    return {'slug':row['slug'],'title':row['title'],'description':row['description'],'links':json.loads(row['links_json']),'published':bool(row['published'])}

def public_html(row):
    page=page_payload(row)
    esc=lambda text:html.escape(text,quote=True)
    links=''.join('<a rel="noopener noreferrer nofollow" href="'+esc(link['url'])+'">'+esc(link['label'])+'<small>'+esc(urlparse(link['url']).hostname or '')+'</small></a>' for link in page['links'])
    return '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>'+esc(page['title'])+'</title><style>body{margin:0;padding:24px;background:#111b2c;color:#ecf4ff;font:16px/1.5 system-ui}main{max-width:550px;margin:6vh auto}h1{font-size:clamp(2rem,7vw,3rem)}p{white-space:pre-wrap;overflow-wrap:anywhere;color:#b9c9dd}a{display:block;color:#f0f7ff;text-decoration:none;padding:17px;margin:12px 0;background:#243654;border-radius:14px;overflow-wrap:anywhere}a:focus-visible{outline:2px solid #fff}small{display:block;color:#b9c9dd;font-size:.8rem}footer{margin-top:30px;font-size:.8rem;color:#91aac7}</style><main><h1>'+esc(page['title'])+'</h1><p>'+esc(page['description'])+'</p>'+links+'<footer>Страница ссылок · LinkOS</footer></main></html>'
