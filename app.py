import os
import re
import requests
from concurrent.futures import ThreadPoolExecutor
from bs4 import BeautifulSoup
from flask import Flask, jsonify, request, Response
from urllib.parse import urlparse

app = Flask(__name__)
app.json.ensure_ascii = False
BASE = "https://wap.che168.com"

def translate_title(t):
    for a,b in {"探岳":"Volkswagen Tayron","两驱":"передний привод","四驱":"полный привод","豪华":"Luxury","进阶版":"Advanced","尊贵":"Premium","舒适":"Comfort","合肥":"Хэфэй","90天回购保障":"гарантия обратного выкупа 90 дней","黑金会员":"участник Black Gold"}.items():
        t=t.replace(a,b)
    return t


import time
from datetime import datetime
from zoneinfo import ZoneInfo
_rate_cache = (0, 0, "")
def exchange_rate():
    global _rate_cache
    day = datetime.now(ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y")
    if _rate_cache[0] > time.time() and _rate_cache[2] == day:
        return _rate_cache[1], day
    try:
        import xml.etree.ElementTree as ET
        res = requests.get("https://www.cbr.ru/scripts/XML_daily.asp", params={"date_req":day.replace(".","/")}, timeout=8)
        res.raise_for_status()
        root = ET.fromstring(res.content)
        for v in root.findall("Valute"):
            if v.findtext("CharCode") == "CNY":
                base = float(v.findtext("Value").replace(",", ".")) / int(v.findtext("Nominal"))
                rate = round(base + float(os.environ.get("CNY_RATE_SPREAD", "0.2664")), 4)
                if 1 < rate < 100:
                    _rate_cache = (time.time()+900, rate, day)
                    return rate, root.attrib.get("Date", day)
    except (requests.RequestException, ValueError, ET.ParseError):
        pass
    return 0, ""

def number(pattern, text):
    m = re.search(pattern, text)
    return float(m.group(1)) if m else None

def page(n):
    url = BASE + "/china/dazhong/tanyue/a0_0msdgscncgpi1ltocsp%dexa0/" % (1+3*(n-1))
    response = requests.get(url, timeout=8)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    result = []
    for a in soup.find_all("a", href=True):
        t = a.get_text(" ", strip=True)
        if "探岳" not in t or not re.search(r"20\d{2}款", t):
            continue
        link = requests.compat.urljoin(url, a["href"])
        if not link.startswith("https://") or link == url:
            continue
        images = []
        for img in a.select(".card-left img, img.card-abs-img"):
            src = img.get("data-src") or img.get("data-original") or img.get("src")
            if src:
                src = requests.compat.urljoin(url, src)
                if src.startswith("https://") and re.search(r"autohome|che168|autoimg\.cn", src, re.I) and not re.search(r"logo|icon|badge|chengxin|\.svg", src, re.I) and src not in images:
                    images.append("/api/photo?url="+requests.utils.quote(src, safe=""))
        price_node = a.select_one(".price-title, .price")
        price = number(r"([\d.]+)\s*万", price_node.get_text("", strip=True)) if price_node else number(r"([\d.]+)\s*万(?:元)?\s*$", t)
        if price is None and a.get("data-price"):
            raw = a["data-price"].strip()
            if re.fullmatch(r"\d+(?:\.\d+)?", raw) and 0 < float(raw) < 1000:
                price = float(raw)
        mileage = number(r"([\d.]+)\s*万公里", t)
        trim = re.search(r"\d{3}\s*TSI", t, re.I)
        trim = trim.group().replace(" ","").upper() if trim else ""
        year = re.search(r"(20\d{2})款", t).group(1)
        meta = a.select_one(".card-kj")
        info = a.select(".car-info span")
        heading = a.select_one("h3")
        full_title = heading.get_text(" ",strip=True) if heading else ""
        result.append(dict(spec_id=meta.get("specid") if meta else None, listing_id=meta.get("infoid") if meta else None, city=translate_title(info[0].get_text(" ",strip=True)) if info else None, catalog_year=info[1].get_text(" ",strip=True) if len(info)>1 else None, full_trim=translate_title(full_title), source_title=t, translated_title=translate_title(t), title="Volkswagen Tayron "+year+" "+trim, year=year, trim=trim, mileage=round(mileage*10000) if mileage is not None else None, images=images, url=link, source_price=price*10000 if price is not None else None))
    return result

@app.route("/api/photo")
def photo():
    url = request.args.get("url", "")
    u = urlparse(url)
    if u.scheme != "https" or u.hostname != "2sc2.autoimg.cn" or u.port not in (None, 443):
        return "", 400
    try:
        with requests.get(url, headers={"Referer": BASE+"/", "User-Agent":"Mozilla/5.0"}, timeout=10, allow_redirects=False, stream=True) as resp:
            kind = resp.headers.get("Content-Type","").split(";")[0]
            if resp.status_code != 200 or kind not in ("image/jpeg","image/png","image/webp"):
                return "", 502
            data = bytearray()
            for chunk in resp.iter_content(65536):
                data.extend(chunk)
                if len(data)>10000000:
                    return "", 502
            return Response(bytes(data), mimetype=kind, headers={"Cache-Control":"public, max-age=86400"})
    except requests.RequestException:
        return "", 502


# Factory reference: VW / Autohome Tayron specification tables.
FACTORY_SPECS = {
    "58703": {"engine":"1395 см³","power":"110 кВт","drive":"Передний","transmission":"7-ступенчатая DSG","fuel":"Бензин"},
    "36350": {"engine":"1984 см³","power":"137 кВт","drive":"Передний","transmission":"7-ступенчатая DSG","fuel":"Бензин","emissions":"China V"},
    "49103": {"engine":"1984 см³","power":"137 кВт","drive":"Передний","transmission":"7-ступенчатая DSG","fuel":"Бензин"},
}
def factory_specs(spec_id):
    return FACTORY_SPECS.get(str(spec_id), {})

@app.route("/api/cars")
def cars():
    rate, rate_date = exchange_rate()
    result, errors, seen = [], [], set()
    with ThreadPoolExecutor(max_workers=5) as pool:
        n = max(1, min(100, request.args.get("page", 1, type=int)))
        jobs = {n:pool.submit(page,n)}
        for n, job in jobs.items():
            try:
                for c in job.result():
                    if c["url"] in seen:
                        continue
                    seen.add(c["url"])
                    p = c["source_price"]
                    c["factory_specs"] = factory_specs(c.get("spec_id"))
                    c["cost"] = None
                    c["source_price"] = round(p+float(os.environ.get("CAR_MARKUP_CNY","10000"))) if p is not None else None
                    c["model_description"] = translate_title(re.sub(r"\d+(?:\.\d+)?\s*万(?:元)?\s*$", "", c.get("source_title",""))) 
                    c.pop("source_title", None)
                    c.pop("translated_title", None)
                    c["price_available"] = p is not None
                    if p is not None and rate > 0:
                        sale = (p+float(os.environ.get("CAR_MARKUP_CNY","10000")))*rate
                        china = 17000*rate
                        c["cost"] = dict(car=round(sale), china=round(china), transfer=round((sale+china)*.02), broker=50000, delivery=190000, agent=50000, customs=None)
                    result.append(c)
            except Exception:
                errors.append(n)
    return jsonify(cars=result, failed_pages=errors, rate=rate or None, rate_date=rate_date, rate_source="ЦБ РФ + фиксированная надбавка", page=n, pages=46)

@app.route("/api/diagnostic")
def diagnostic():
    urls = {
        "catalog": BASE + "/china/dazhong/tanyue/a0_0msdgscncgpi1ltocsp1exa0/",
        "detail": "https://pcm.che168.com/2023/cardetail_rn/index?infoid=60485492&pvareaid=108223"
    }
    def inspect(item):
        key, url = item
        try:
            resp = requests.get(url, timeout=10, headers={"User-Agent":"Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/130.0.0.0 Mobile Safari/537.36"})
            soup = BeautifulSoup(resp.text, "html.parser")
            anchors = [a for a in soup.find_all("a", href=True) if "探岳" in a.get_text(" ",strip=True)]
            return key, dict(status=resp.status_code, final_url=resp.url, size=len(resp.content), scripts=[x.get("src") for x in soup.find_all("script") if x.get("src")][:30], sample_cards=[str(a)[:6000] for a in anchors[:2]], images=[str(x)[:500] for x in soup.find_all("img")[:15]], inline_scripts=[x.get_text()[:2500] for x in soup.find_all("script") if not x.get("src")][:8], text=soup.get_text(" ",strip=True)[:1500])
        except requests.RequestException as e:
            return key, dict(error=str(e))
    with ThreadPoolExecutor(max_workers=2) as pool:
        return jsonify(dict(pool.map(inspect, urls.items())))


def che168_api(path, params, referer):
    import hashlib
    params = {k:str(v) for k,v in params.items()}
    params.update(_appid="2sc.m", v="11.41.5")
    payload = "com.rnw.www" + "".join(k+params[k] for k in sorted(params)) + "com.rnw.www"
    params["_sign"] = hashlib.md5(payload.encode("utf-8")).hexdigest()
    r = requests.get("https://apiuscdt.che168.com"+path, params=params,
        headers={"User-Agent":"Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/130.0.0.0 Mobile Safari/537.36","Referer":referer,"Origin":"https://pcm.che168.com"},
        timeout=8, allow_redirects=False)
    r.raise_for_status()
    data = r.json()
    if data.get("returncode") != 0:
        raise ValueError("Che168 API returncode="+str(data.get("returncode"))[:40])
    return data.get("result")

def api_car_detail(infoid):
    import uuid
    ref = "https://pcm.che168.com/2023/cardetail_rn/index?infoid="+infoid
    params = dict(infoid=infoid, deviceid=str(uuid.uuid4()), gpscid=0, iscardetailab="B", encryptinfo="")
    def get(path, p):
        try:
            return che168_api(path,p,ref)
        except (requests.RequestException, ValueError, TypeError):
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(get,"/apic/v2/car/getcarinfo",params)
        b = pool.submit(get,"/api/v1/car/getparamtypeitems",dict(infoid=infoid))
        car, groups = a.result(), b.result()
    car = car if isinstance(car,dict) else {}
    specs, equipment, images = {}, [], []
    labels = {"首次上牌时间":"registration","生产日期":"production","出厂日期":"production","排量(mL)":"engine","最大功率(kW)":"power","最大马力(Ps)":"horsepower","驱动方式":"drive","变速箱":"transmission","燃料形式":"fuel","环保标准":"emissions","车型名称":"trim","车身颜色":"color"}
    for group in groups if isinstance(groups,list) else []:
        if not isinstance(group,dict): continue
        for item in group.get("data") or []:
            if not isinstance(item,dict): continue
            name, val = item.get("name"), item.get("content")
            if not isinstance(val,(str,int,float)) or str(val) in ("","-"): continue
            val = str(val)
            equipment.append(dict(name=name,content=val,group=group.get("title")))
            key = labels.get(name)
            if key:
                specs[key] = val + (" см³" if key=="engine" else " кВт" if key=="power" else "")
    def collect(obj):
        if isinstance(obj,list):
            for x in obj: collect(x)
        elif isinstance(obj,dict):
            for x in obj.values(): collect(x)
        elif isinstance(obj,str):
            x = requests.compat.urljoin(ref,obj)
            if urlparse(x).scheme=="https" and urlparse(x).hostname=="2sc2.autoimg.cn" and "autohomecar" in x and x not in images:
                images.append(x)
    collect(car.get("piclist",[]))
    remark = car.get("remark") or ""
    if not isinstance(remark,str): remark = ""
    if not car and not specs: return None
    return dict(images=["/api/photo?url="+requests.utils.quote(x,safe="") for x in images][:100],
        description=translate_title(remark), specs=specs, equipment=equipment, source="Che168 API")



from threading import Lock
_browser_lock=Lock()
def browser_gallery(infoid):
    from playwright.sync_api import sync_playwright
    url="https://pcm.che168.com/2023/cardetail_rn/index?infoid="+infoid
    with _browser_lock:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True)
            try:
                page=browser.new_page(viewport={"width":390,"height":844},is_mobile=True,has_touch=True)
                gallery=[]
                def response(res):
                    if "/car/getcarinfo?" not in res.url:return
                    try:
                        result=res.json().get("result")
                    except Exception:return
                    def walk(obj):
                        if isinstance(obj,dict):
                            for k,v in obj.items():
                                if k.lower()=="piclist": collect(v)
                                elif isinstance(v,(dict,list)):walk(v)
                        elif isinstance(obj,list):
                            for v in obj:walk(v)
                    def collect(obj):
                        if isinstance(obj,dict):
                            for v in obj.values():collect(v)
                        elif isinstance(obj,list):
                            for v in obj:collect(v)
                        elif isinstance(obj,str):
                            u=requests.compat.urljoin(url,obj)
                            if urlparse(u).hostname=="2sc2.autoimg.cn" and "autohomecar" in u and u not in gallery:gallery.append(u)
                    walk(result)
                page.on("response",response)
                page.goto(url,wait_until="domcontentloaded",timeout=20000)
                page.wait_for_timeout(6000)
                return dict(images=["/api/photo?url="+requests.utils.quote(u,safe="") for u in gallery][:100],title=page.title(),source="browser")
            finally:browser.close()

@app.route("/api/browser-test")
def browser_test():
    try:return jsonify(browser_gallery("60485492"))
    except Exception as e:return jsonify(error=type(e).__name__,message=str(e)[:700]),502



@app.route("/api/catalog-data-test")
def catalog_data_test():
    url=BASE+"/china/dazhong/tanyue/a0_0msdgscncgpi1ltocsp1exa0/"
    r=requests.get(url,timeout=12)
    soup=BeautifulSoup(r.text,"html.parser")
    cards=[a for a in soup.find_all("a",href=True) if "infoid=" in a["href"] and "探岳" in a.get_text(" ",strip=True)]
    scripts=[dict(id=x.get("id"),type=x.get("type"),size=len(x.get_text()),sample=x.get_text()[:1000]) for x in soup.find_all("script") if len(x.get_text())>100]
    return jsonify(card_count=len(cards),sample_card=str(cards[0])[:16000] if cards else "",scripts=scripts[:20],field_counts={k:r.text.lower().count(k.lower()) for k in ["piclist","imageList","specid","carid","排量","首次上牌","最大功率","生产日期","autohomecar"]})


@app.route("/api/dealer-test")
def dealer_test():
    url="https://www.che168.com/dealer/113985/60619426.html"
    try:
        r=requests.get(url,timeout=12,allow_redirects=False)
        soup=BeautifulSoup(r.text,"html.parser")
        images=[]
        for img in soup.find_all("img"):
            for attr in ("src","data-src","data-original","data-url"):
                v=img.get(attr)
                if v and "autohomecar" in v and v not in images:images.append(v)
        return jsonify(status=r.status_code,size=len(r.content),title=soup.title.get_text(strip=True) if soup.title else "",location=r.headers.get("Location"),image_count=len(images),images=images[:60],text=soup.get_text(" ",strip=True)[:500])
    except requests.RequestException as e:return jsonify(error=type(e).__name__),502

@app.route("/api/desktop-test")
def desktop_test():
    urls=["https://www.che168.com/","https://www.che168.com/china/dazhong/tanyue/","https://wap.che168.com/china/dazhong/tanyue/a0_0msdgscncgpi1ltocsp1exa0/"]
    def inspect(url):
        try:
            r=requests.get(url,timeout=10,headers={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"},allow_redirects=False)
            soup=BeautifulSoup(r.text,"html.parser")
            links=[]
            for a in soup.find_all("a",href=True):
                if "探岳" in a.get_text(" ",strip=True):
                    href=requests.compat.urljoin(url,a["href"])
                    if href not in links:links.append(href)
            return dict(url=url,status=r.status_code,title=soup.title.get_text(strip=True) if soup.title else "",size=len(r.content),location=r.headers.get("Location"),listing_links=links[:12])
        except requests.RequestException as e:return dict(url=url,error=type(e).__name__)
    with ThreadPoolExecutor(max_workers=3) as pool:
        return jsonify(list(pool.map(inspect,urls)))

@app.route("/api/gallery-diagnostic")
def gallery_diagnostic():
    import hashlib
    infoid="60485492"
    ref="https://pcm.che168.com/2023/cardetail_rn/index?infoid="+infoid
    params=dict(infoid=infoid,deviceid="df9092e4-30d1-4cde-be8a-fdce987219cd",gpscid="0",iscardetailab="B",encryptinfo="",_appid="2sc.m",v="11.41.5")
    def probe(path,p,original):
        p=dict(p)
        calculated=hashlib.md5(("com.rnw.www"+"".join(k+p[k] for k in sorted(p))+"com.rnw.www").encode()).hexdigest()
        p["_sign"]=original
        out=dict(signature_matches=calculated==original)
        try:
            r=requests.get("https://apiuscdt.che168.com"+path,params=p,headers={"User-Agent":"Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36","Referer":ref+"&pvareaid=108223"},timeout=10,allow_redirects=False)
            out.update(status=r.status_code,content_type=r.headers.get("Content-Type",""))
            if "html" in r.headers.get("Content-Type","").lower():
                soup=BeautifulSoup(r.text,"html.parser")
                out["html_title"]=soup.title.get_text(strip=True)[:200] if soup.title else ""
                out["html_text"]=soup.get_text(" ",strip=True)[:500]
                out["html_size"]=len(r.content)
                out["script_count"]=len(soup.find_all("script"))
                return out
            d=r.json()
            result=d.get("result")
            out.update(returncode=d.get("returncode"),message=str(d.get("message",""))[:200],result_type=type(result).__name__)
            def fields(obj,depth=0):
                if depth>3:return type(obj).__name__
                if isinstance(obj,dict):return {k:fields(v,depth+1) for k,v in list(obj.items())[:100]}
                if isinstance(obj,list):return {"count":len(obj),"first":fields(obj[0],depth+1) if obj else None}
                return type(obj).__name__
            out["structure"]=fields(result)
        except (requests.RequestException,ValueError) as e:
            out["error"]=type(e).__name__
        return out
    with ThreadPoolExecutor(max_workers=2) as pool:
        a=pool.submit(probe,"/apic/v2/car/getcarinfo",params,"42c24b9ebc7101614febdca72f03ff18")
        b=pool.submit(probe,"/api/v1/car/getparamtypeitems",dict(infoid=infoid,_appid="2sc.m",v="11.41.5"),"59d1d73110c239f6438b0d0db37f71e2")
        return jsonify(car=a.result(),specs=b.result())

@app.route("/api/detail")
def detail():
    url = request.args.get("url", "")
    u = urlparse(url)
    if u.scheme != "https" or u.hostname not in ("wap.che168.com", "www.che168.com", "che168.com", "pcm.che168.com"):
        return jsonify(error="Недопустимый адрес"), 400
    from urllib.parse import parse_qs
    infoid = parse_qs(u.query).get("infoid",[""])[0]
    if not infoid:
        match = re.search(r"/(\d{6,12})(?:\.html|/|$)",u.path)
        infoid = match.group(1) if match else ""
    if re.fullmatch(r"\d{6,12}",infoid):
        data = api_car_detail(infoid)
        if data and (data["images"] or data["specs"]):
            return jsonify(data)
    try:
        response = requests.get(url, timeout=10, allow_redirects=False, headers={"User-Agent":"Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/130.0.0.0 Mobile Safari/537.36", "Referer":BASE+"/"})
        response.raise_for_status()
        for _ in range(3):
            if not response.is_redirect:
                break
            target = requests.compat.urljoin(response.url, response.headers.get("Location",""))
            dest = urlparse(target)
            if dest.scheme != "https" or dest.hostname not in ("wap.che168.com","www.che168.com","che168.com","pcm.che168.com") or dest.port not in (None,443):
                return jsonify(error="Недопустимое перенаправление"), 502
            response = requests.get(target, timeout=8, allow_redirects=False, headers={"User-Agent":"Mozilla/5.0","Referer":BASE+"/"})
            response.raise_for_status()
        if response.is_redirect:
            return jsonify(error="Источник перенаправляет запрос"), 502
        soup = BeautifulSoup(response.text, "html.parser")
        images = []
        for img in soup.find_all("img"):
            src = img.get("data-src") or img.get("data-original") or img.get("src") or ""
            src = requests.compat.urljoin(response.url, src)
            if re.search(r"autohome|che168|autoimg\.cn", src, re.I) and re.search(r"\.(jpg|jpeg|webp)(?:\?|$)", src, re.I) and not re.search(r"logo|icon|badge|chengxin|avatar", src, re.I) and src not in images:
                images.append(src)
        raw = response.text.replace("\\/", "/")
        for src in re.findall(r'(?:https:)?//2sc2\.autoimg\.cn/[^\s"<>\\]+?\.(?:jpg|jpeg|webp)', raw, re.I):
            src = requests.compat.urljoin(url, src)
            if src not in images and "autohomecar" in src.lower():
                images.append(src)
        meta = soup.find("meta", attrs={"name":"description"})
        specs = {}
        for label, key in [("生产日期","production"),("出厂日期","production"),("上牌时间","registration"),("首次上牌","registration"),("排量(mL)","engine"),("排量","engine"),("最大功率","power"),("最大马力","power"),("驱动方式","drive"),("变速箱","transmission"),("燃料类型","fuel"),("车身颜色","color"),("颜色","color"),("车辆所在地","city"),("所在地","city"),("排放标准","emissions"),("变速箱类型","transmission"),("出厂时间","production"),("生产时间","production"),("发动机排量","engine"),("最大功率(kW)","power"),("最大马力(Ps)","power")]:
            for node in soup.find_all(string=lambda x: x and x.strip().rstrip("：:")==label):
                parent = node.parent
                val = parent.find_next_sibling()
                if key not in specs and val and 0 < len(val.get_text(" ",strip=True)) < 60:
                    specs[key] = val.get_text(" ",strip=True)
                    break
        description = ""
        for selector in [".car-description", ".car-desc", ".seller-description", '[class*="sellerDesc"]']:
            node = soup.select_one(selector)
            if node and node.get_text(" ",strip=True):
                description = node.get_text(" ",strip=True)[:3000]
                break
        unique = {}
        for x in images:
            if urlparse(x).hostname == "2sc2.autoimg.cn" and "autohomecar" in x.lower():
                key = x.split("autohomecar__")[-1].split(".jpg")[0].split(".webp")[0]
                unique[key] = x
        return jsonify(images=["/api/photo?url="+requests.utils.quote(x,safe="") for x in unique.values()][:100], description=translate_title(description), specs=specs)
    except requests.RequestException:
        return jsonify(error="Источник недоступен"), 502

@app.route("/")
def index():
    return app.send_static_file("index.html")


# EEC Decision 107, Annex 2, Table 2: conventional passenger cars, personal use.
DUTY_VOLUME = [(1000,1.5,3),(1500,1.7,3.2),(1800,2.5,3.5),(2300,2.7,4.8),(3000,3,5),(float("inf"),3.6,5.7)]
DUTY_VALUE = [(8500,.54,2.5),(16700,.48,3.5),(42300,.48,5.5),(84500,.48,7.5),(169000,.48,15),(float("inf"),.48,20)]

def customs_duty(age_group, cc, value_eur, eur_rub):
    if age_group not in ("0-3","3-5","5+") or not (cc>0 and value_eur>0 and eur_rub>0):
        raise ValueError("Invalid customs inputs")
    if age_group=="0-3":
        _, pct, minimum = next(row for row in DUTY_VALUE if value_eur<=row[0])
        return round(max(value_eur*pct,cc*minimum)*eur_rub)
    row = next(row for row in DUTY_VOLUME if cc<=row[0])
    return round(cc*row[1 if age_group=="3-5" else 2]*eur_rub)


# 2026 recycling coefficients for conventional M1 engines 1001–2000 cc.
RECYCLE_2026 = [(117.68,40.04,70.44),(139.75,45,74.64),(161.81,47.64,79.2),(183.88,50.52,83.88),(205.94,57.12,91.92),(228,64.56,100.56),(250.07,72.96,110.16),(272.13,83.16,120.6),(294.20,94.8,132),(316.26,108,144.6),(338.33,123.24,158.4),(367.75,140.4,173.4),(float("inf"),160.08,189.84)]

def recycling_fee(age_group, cc, kw, eligible):
    from math import isfinite
    if datetime.now(ZoneInfo("Europe/Moscow")).year != 2026:
        return None
    if age_group not in ("0-3","3-5","5+") or not (cc>0 and isfinite(kw) and kw>0):
        raise ValueError("Invalid recycling inputs")
    old = age_group!="0-3"
    if eligible and cc<=3000 and kw<=117.68:
        return 5200 if old else 3400
    if eligible and 2000<cc<=3000 and 117.68<kw<=205.94:
        rows = [(139.75,115.34,172.8),(161.81,118.2,175.08),(183.88,120.12,177.6),(205.94,126,183)]
        row = next(row for row in rows if kw<=row[0])
        return round(20000*row[2 if old else 1])
    if not 1000<cc<=2000:
        return None
    row = next(row for row in RECYCLE_2026 if kw<=row[0])
    return round(20000*row[2 if old else 1])

# PP RF 1637, as amended by 1638: effective 2026-01-01.
CLEARANCE_FEES = [(200000,1231),(450000,2462),(1200000,4924),(2700000,13541),(4200000,18465),(5500000,21344),(10000000,49240),(float("inf"),73860)]

def clearance_fee(value_rub):
    if not value_rub > 0:
        raise ValueError("Invalid customs value")
    return next(fee for ceiling,fee in CLEARANCE_FEES if value_rub <= ceiling)

@app.route("/api/customs/duty")
def duty_api():
    try:
        import math
        import xml.etree.ElementTree as ET
        cc = request.args.get("cc",type=int)
        value = request.args.get("value_cny",type=float)
        group = request.args.get("age_group","")
        if not cc or not value or not math.isfinite(value) or cc>20000 or value>100000000:
            raise ValueError()
        response = requests.get("https://www.cbr.ru/scripts/XML_daily.asp",timeout=8)
        response.raise_for_status()
        root = ET.fromstring(response.content)
        rates = {v.findtext("CharCode"):float(v.findtext("Value").replace(",","."))/int(v.findtext("Nominal")) for v in root.findall("Valute")}
        duty = customs_duty(group,cc,value*rates["CNY"]/rates["EUR"],rates["EUR"])
        kw = request.args.get("kw",type=float)
        recycling = recycling_fee(group,cc,kw,request.args.get("eligible")=="1") if kw is not None else None
        fee = clearance_fee(value*rates["CNY"])
        total = duty+fee+recycling if recycling is not None else None
        return jsonify(duty=duty, currency_date=root.attrib.get("Date"), customs_value_rub=round(value*rates["CNY"]), recycling=recycling, clearance_fee=fee, total=total, source="EEC 107 Annex 2 Table 2")
    except (ValueError,TypeError):
        return jsonify(error="Проверьте объём, возраст и таможенную стоимость"),400
    except (requests.RequestException,ET.ParseError,KeyError):
        return jsonify(error="Курс ЦБ недоступен"),502


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT",8080)))
