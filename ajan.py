import os
import re
import json
import time
import html
import urllib.request
import urllib.parse
import urllib.error
import xml.etree.ElementTree as ET

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser


# ============================================================
# AYARLAR
# ============================================================

BASE_URL = "https://www.resmigazete.gov.tr"
OGM_RSS = "https://ogm.meb.gov.tr/meb_iys_dosyalar/xml/rss_duyurular.xml"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip()
GEMINI_FALLBACK_MODEL = os.getenv(
    "GEMINI_FALLBACK_MODEL", "gemini-3.8-flash"
).strip()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
GITHUB_OWNER = os.getenv("GITHUB_REPOSITORY_OWNER", "").strip()

GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS", "").strip()
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "")

TURKEY_TZ = timezone(timedelta(hours=3))
NOW = datetime.now(TURKEY_TZ)
TODAY = NOW.strftime("%Y-%m-%d")
DISPLAY_DATE = NOW.strftime("%d.%m.%Y")

MAX_ITEMS = 60
MAX_DESCRIPTION = 200
MAX_CONTENT = 1500

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "*/*",
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8"
}

items = []
source_status = {}
source_errors = []


# ============================================================
# EKRANA İLERLEME YAZ
# ============================================================

def log(message):
    print(f"[{datetime.now(TURKEY_TZ).strftime('%H:%M:%S')}] {message}", flush=True)


# ============================================================
# HTTP İSTEKLERİ
# ============================================================

def request_url(url, headers=None, data=None, timeout=30, retries=2):

    request_headers = HEADERS.copy()

    if headers:
        request_headers.update(headers)

    for attempt in range(retries + 1):

        try:
            request = urllib.request.Request(
                url,
                data=data,
                headers=request_headers,
                method="POST" if data is not None else "GET"
            )

            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()

        except Exception as error:

            log(
                f"İstek hatası ({attempt + 1}/{retries + 1}): "
                f"{str(error)[:250]}"
            )

            if attempt < retries:
                time.sleep(3)

    raise RuntimeError(f"Adres açılamadı: {url}")


# ============================================================
# TARİH İŞLEMLERİ
# ============================================================

def parse_date(value):

    if not value:
        return None

    value = value.strip()

    formats = [
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M %z",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d"
    ]

    for date_format in formats:

        try:
            parsed = datetime.strptime(value, date_format)

            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=TURKEY_TZ)

            return parsed.astimezone(TURKEY_TZ)

        except ValueError:
            continue

    return None


def is_recent(date_value):

    parsed = parse_date(date_value)

    if parsed is None:
        return False

    return NOW - timedelta(hours=24) <= parsed <= NOW + timedelta(minutes=5)


def format_date(value):

    parsed = parse_date(value)

    if parsed:
        return parsed.strftime("%d.%m.%Y %H:%M")

    return value or DISPLAY_DATE


# ============================================================
# DOSYA OKUMA
# ============================================================

def read_lines(filename):

    if not os.path.exists(filename):
        log(f"{filename} bulunamadı.")
        return []

    try:
        with open(filename, "r", encoding="utf-8-sig") as file:
            return [
                line.strip()
                for line in file
                if line.strip() and not line.strip().startswith("#")
            ]

    except Exception as error:
        log(f"{filename} okunamadı: {error}")
        return []


# ============================================================
# HTML TEMİZLEME
# ============================================================

class TextExtractor(HTMLParser):

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):

        if tag in ("script", "style", "noscript", "svg"):
            self.skip_depth += 1

        elif tag in ("p", "div", "br", "li", "h1", "h2", "h3"):
            if self.skip_depth == 0:
                self.parts.append("\n")

    def handle_endtag(self, tag):

        if tag in ("script", "style", "noscript", "svg"):
            self.skip_depth = max(0, self.skip_depth - 1)

        elif tag in ("p", "div", "li"):
            if self.skip_depth == 0:
                self.parts.append("\n")

    def handle_data(self, data):

        if self.skip_depth == 0:
            self.parts.append(data)

    def get_text(self):

        text = html.unescape(" ".join(self.parts))
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n\s*\n+", "\n", text)

        return text.strip()


def clean_html(content):

    parser = TextExtractor()

    try:
        parser.feed(content)
        return parser.get_text()

    except Exception:
        return re.sub(r"<[^>]+>", " ", content)


# ============================================================
# RSS OKUMA
# ============================================================

def get_xml_items(url):

    data = request_url(url)

    root = ET.fromstring(data)

    results = []

    for element in root.iter():

        if element.tag.split("}")[-1] == "item":
            results.append(element)

    return results


def get_xml_text(element, *names):

    for child in element.iter():

        tag = child.tag.split("}")[-1].lower()

        if tag in [name.lower() for name in names]:

            value = child.text or ""

            if value.strip():
                return value.strip()

            href = child.attrib.get("href")

            if href:
                return href.strip()

    return ""


def parse_rss_item(element, source_name):

    title = get_xml_text(element, "title")

    link = get_xml_text(element, "link")

    description = get_xml_text(
        element, "description", "summary", "content"
    )

    date_value = get_xml_text(
        element,
        "pubDate",
        "published",
        "updated",
        "date"
    )

    if not title or not link:
        return None

    description = clean_html(description)
    description = description[:MAX_DESCRIPTION]

    return {
        "title": html.unescape(title).strip(),
        "url": urllib.parse.urljoin(link, link),
        "date": format_date(date_value),
        "date_raw": date_value,
        "source": source_name,
        "description": description
    }


# ============================================================
# MADDE EKLEME VE TEKRAR KONTROLÜ
# ============================================================

def normalize_url(url):

    url = html.unescape(url.strip())

    url = urllib.parse.urldefrag(url)[0]

    return url.rstrip("/")


def add_item(item):

    if not item:
        return False

    item["url"] = normalize_url(item["url"])

    if not item["url"].startswith(("http://", "https://")):
        return False

    if not item["title"]:
        return False

    for existing in items:

        if existing["url"] == item["url"]:
            return False

    item["description"] = (
        item.get("description", "")[:MAX_DESCRIPTION]
    )

    items.append(item)

    return True


# ============================================================
# RESMÎ GAZETE
# ============================================================

class GazetteParser(HTMLParser):

    def __init__(self):
        super().__init__()

        self.results = []
        self.active_depth = 0
        self.div_depth = 0
        self.current = None
        self.anchor_depth = 0

    def handle_starttag(self, tag, attrs):

        attrs = dict(attrs)

        if tag == "div":

            classes = attrs.get("class", "").split()

            if self.current is None and "fihrist-item" in classes:
                self.current = {
                    "title": "",
                    "url": ""
                }
                self.div_depth = 1

            elif self.current is not None:
                self.div_depth += 1

        elif tag == "a" and self.current is not None:

            if not self.current["url"]:
                self.current["url"] = attrs.get("href", "")
                self.anchor_depth = 1

            elif self.anchor_depth:
                self.anchor_depth += 1

    def handle_data(self, data):

        if self.current is not None and self.anchor_depth:
            self.current["title"] += data

    def handle_endtag(self, tag):

        if self.current is None:
            return

        if tag == "a" and self.anchor_depth:
            self.anchor_depth -= 1

        elif tag == "div":

            self.div_depth -= 1

            if self.div_depth <= 0:

                if self.current["title"].strip() and self.current["url"]:

                    self.results.append(self.current)

                self.current = None
                self.div_depth = 0
                self.anchor_depth = 0


def collect_gazette():

    log("Resmî Gazete okunuyor...")

    url = f"{BASE_URL}/fihrist?tarih={TODAY}"

    try:

        data = request_url(url)

        try:
            content = data.decode("utf-8")

        except UnicodeDecodeError:
            content = data.decode("windows-1254", errors="replace")

        parser = GazetteParser()
        parser.feed(content)

        count = 0

        for entry in parser.results:

            title = re.sub(
                r"^[\s–—-]+",
                "",
                html.unescape(entry["title"])
            ).strip()

            link = urllib.parse.urljoin(BASE_URL, entry["url"])

            if add_item({
                "title": title,
                "url": link,
                "date": DISPLAY_DATE,
                "date_raw": NOW.isoformat(),
                "source": "Resmî Gazete",
                "description": ""
            }):
                count += 1

        source_status["Resmî Gazete"] = f"{count} madde"

        log(f"Resmî Gazete: {count} madde alındı.")

    except Exception as error:

        source_status["Resmî Gazete"] = f"HATA: {error}"
        log(f"Resmî Gazete okunamadı: {error}")


# ============================================================
# OGM RSS
# ============================================================

def collect_ogm():

    log("OGM duyuru ve haberleri okunuyor...")

    try:

        entries = get_xml_items(OGM_RSS)

        count = 0

        for element in entries[:15]:

            item = parse_rss_item(element, "MEB Ortaöğretim Genel Müdürlüğü")

            if not item or not is_recent(item["date_raw"]):
                continue

            if add_item(item):
                count += 1

        source_status["OGM RSS"] = f"{count} madde"

        log(f"OGM: {count} madde alındı.")

    except Exception as error:

        source_status["OGM RSS"] = f"HATA: {error}"
        log(f"OGM RSS hatası: {error}")


# ============================================================
# GOOGLE HABERLER RSS
# ============================================================

def collect_google_news(interests):

    log("Google Haberler kaynakları taranıyor...")

    total = 0

    for interest in interests:

        try:

            query = urllib.parse.quote(interest, safe="")

            url = (
                "https://news.google.com/rss/search?q="
                + query
                + "+when:1d&hl=tr&gl=TR&ceid=TR:tr"
            )

            entries = get_xml_items(url)

            count = 0

            for element in entries[:5]:

                item = parse_rss_item(element, "Google Haberler")

                if not item or not is_recent(item["date_raw"]):
                    continue

                if add_item(item):
                    count += 1
                    total += 1

            log(f"Google Haberler [{interest}]: {count} madde.")

        except Exception as error:

            source_errors.append(
                f"Google Haberler [{interest}]: {error}"
            )

            log(f"Google Haberler hatası [{interest}]: {error}")

    source_status["Google Haberler"] = f"{total} madde"


# ============================================================
# EK RSS KAYNAKLARI
# ============================================================

def collect_extra_rss(sources):

    log("Ek RSS kaynakları okunuyor...")

    total = 0

    for source_url in sources:

        try:

            entries = get_xml_items(source_url)

            source_name = urllib.parse.urlparse(
                source_url
            ).netloc or source_url

            count = 0

            for element in entries[:10]:

                item = parse_rss_item(element, source_name)

                if not item or not is_recent(item["date_raw"]):
                    continue

                if add_item(item):
                    count += 1
                    total += 1

            log(f"{source_name}: {count} madde alındı.")

        except Exception as error:

            source_errors.append(
                f"Ek RSS [{source_url}]: {error}"
            )

            log(f"Ek RSS hatası: {error}")

    source_status["Ek RSS kaynakları"] = f"{total} madde"


# ============================================================
# SON 7 ISSUE İÇERİSİNDEKİ LİNKLER
# ============================================================

def get_previous_links():

    log("Son 7 GitHub Issue kontrol ediliyor...")

    url = (
        f"https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/issues?state=all&per_page=7"
    )

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }

    try:

        data = request_url(url, headers=headers)

        issues = json.loads(data.decode("utf-8"))

        previous_links = set()

        for issue in issues:

            body = issue.get("body") or ""

            urls = re.findall(
                r"https?://[^\s<>\"')\]]+",
                body
            )

            for link in urls:

                previous_links.add(normalize_url(link))

        log(f"Önceki issue'lardan {len(previous_links)} bağlantı bulundu.")

        return previous_links

    except Exception as error:

        source_status["Önceki Issue kontrolü"] = f"HATA: {error}"

        log(f"Önceki issue kontrolü başarısız: {error}")

        raise RuntimeError(
            f"Tekrar kontrolü yapılamadı: {error}"
        )


def remove_previous_items():

    previous_links = get_previous_links()

    before = len(items)

    items[:] = [
        item for item in items
        if normalize_url(item["url"]) not in previous_links
    ]

    removed = before - len(items)

    log(f"Tekrar eden {removed} madde çıkarıldı.")

    source_status["Tekrar kontrolü"] = (
        f"{removed} tekrar çıkarıldı"
    )


# ============================================================
# MAKSİMUM 60 MADDE
# ============================================================

def limit_items():

    if len(items) > MAX_ITEMS:

        removed = len(items) - MAX_ITEMS

        del items[MAX_ITEMS:]

        log(f"60 madde sınırı nedeniyle {removed} madde çıkarıldı.")

    log(f"Toplam {len(items)} benzersiz madde hazır.")


# ============================================================
# GEMINI API
# ============================================================

def call_gemini_once(model, prompt):

    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY tanımlanmamış.")

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        + urllib.parse.quote(model, safe="")
        + ":generateContent"
    )

    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "text": prompt
                    }
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.2
        }
    }

    headers = {
        "x-goog-api-key": GEMINI_API_KEY,
        "Content-Type": "application/json"
    }

    data = request_url(
        url,
        headers=headers,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        timeout=180,
        retries=0
    )

    response = json.loads(data.decode("utf-8"))

    candidates = response.get("candidates", [])

    if not candidates:
        raise RuntimeError(
            "Gemini boş cevap verdi: "
            + str(response)[:1000]
        )

    parts = candidates[0].get("content", {}).get("parts", [])

    result = "\n".join(
        part.get("text", "")
        for part in parts
        if part.get("text")
    )

    if not result.strip():
        raise RuntimeError("Gemini metin cevabı döndürmedi.")

    return result.strip()


def call_gemini(prompt):

    errors = []

    log(f"Gemini modeli kullanılıyor: {GEMINI_MODEL}")

    for attempt in range(3):

        try:

            result = call_gemini_once(GEMINI_MODEL, prompt)

            return result, GEMINI_MODEL

        except Exception as error:

            message = str(error)

            errors.append(
                f"{GEMINI_MODEL} deneme {attempt + 1}: {message}"
            )

            log(f"Gemini hatası: {message[:300]}")

            if attempt < 2:
                log("20 saniye bekleniyor...")
                time.sleep(20)

    log(f"Yedek Gemini modeli deneniyor: {GEMINI_FALLBACK_MODEL}")

    try:

        result = call_gemini_once(
            GEMINI_FALLBACK_MODEL,
            prompt
        )

        return result, GEMINI_FALLBACK_MODEL

    except Exception as error:

        errors.append(
            f"{GEMINI_FALLBACK_MODEL}: {str(error)}"
        )

        raise RuntimeError("\n".join(errors))


# ============================================================
# GEMINI JSON SEÇİMİ
# ============================================================

def select_items(interests):

    log("Gemini haber seçimi yapıyor...")

    compact_items = []

    for index, item in enumerate(items, start=1):

        compact_items.append({
            "numara": index,
            "baslik": item["title"],
            "kaynak": item["source"],
            "tarih": item["date"],
            "aciklama": item["description"]
        })

    prompt = f"""
Sen profesyonel bir haber editörüsün.

Aşağıdaki ilgi alanlarını dikkate alarak haberleri değerlendir.

İLGİ ALANLARI:
{json.dumps(interests, ensure_ascii=False)}

HABER LİSTESİ:
{json.dumps(compact_items, ensure_ascii=False)}

GÖREV:

1. Her ilgi alanı için en alakalı en fazla 3 haber seç.
2. Toplam seçilen haber sayısı en fazla 10 olsun.
3. Gerçekten önemli ve kullanıcıya fayda sağlayacak haberleri önceliklendir.
4. Aynı haberi farklı ilgi alanlarında tekrar seçme.
5. Listede bulunmayan haberleri kesinlikle uydurma.
6. Haber numaralarını verilen listeden aynen kullan.
7. Bir ilgi alanına uygun haber yoksa maddeler listesini boş bırak.
8. Haberleri önem ve ilgililik açısından değerlendir.

CEVAP KURALI:

Yalnızca geçerli JSON döndür.
Markdown, açıklama, kod bloğu veya başka metin ekleme.

Beklenen format:

[
  {{
    "ilgi_alani": "İlgi alanı adı",
    "maddeler": [1, 3]
  }}
]
"""

    result, model = call_gemini(prompt)

    time.sleep(5)

    match = re.search(r"\[[\s\S]*\]", result)

    if not match:
        raise RuntimeError(
            "Gemini geçerli JSON dizisi döndürmedi: "
            + result[:1000]
        )

    try:

        selections = json.loads(match.group(0))

    except Exception as error:

        raise RuntimeError(
            f"Gemini JSON okunamadı: {error}"
        )

    if not isinstance(selections, list):
        raise RuntimeError("Gemini JSON formatı geçersiz.")

    valid_interests = set(interests)
    selected_indices = set()
    selected_groups = []

    for group in selections:

        if not isinstance(group, dict):
            continue

        interest = group.get("ilgi_alani")
        numbers = group.get("maddeler", [])

        if interest not in valid_interests:
            continue

        if not isinstance(numbers, list):
            continue

        valid_numbers = []

        for number in numbers:

            if isinstance(number, bool) or not isinstance(number, int):
                continue

            if number < 1 or number > len(items):
                continue

            if number in selected_indices:
                continue

            if len(valid_numbers) >= 3:
                break

            valid_numbers.append(number)
            selected_indices.add(number)

        selected_groups.append({
            "ilgi_alani": interest,
            "maddeler": valid_numbers
        })

        if len(selected_indices) >= 10:
            break

    for interest in interests:

        if not any(
            group["ilgi_alani"] == interest
            for group in selected_groups
        ):

            selected_groups.append({
                "ilgi_alani": interest,
                "maddeler": []
            })

    selected = [
        {
            "number": number,
            "interest": group["ilgi_alani"],
            "item": items[number - 1]
        }
        for group in selected_groups
        for number in group["maddeler"]
    ]

    log(f"Gemini {len(selected)} haber seçti.")

    return selected_groups, selected, model


# ============================================================
# SEÇİLEN HABERLERİN İÇERİĞİNİ GETİR
# ============================================================

def fetch_article(url):

    try:

        data = request_url(url, timeout=30, retries=2)

        if "/eskiler/" in urllib.parse.urlparse(url).path:
            encodings = ["windows-1254", "utf-8"]
        else:
            encodings = ["utf-8", "windows-1254"]

        content = None

        for encoding in encodings:

            try:

                content = data.decode(encoding)
                break

            except UnicodeDecodeError:
                continue

        if content is None:
            content = data.decode("utf-8", errors="replace")

        text = clean_html(content)

        return text[:MAX_CONTENT]

    except Exception as error:

        log(f"Sayfa içeriği alınamadı: {url} - {error}")

        return ""


def fetch_selected_articles(selected):

    log("Seçilen haberlerin içerikleri getiriliyor...")

    for index, entry in enumerate(selected, start=1):

        log(
            f"İçerik okunuyor ({index}/{len(selected)}): "
            f"{entry['item']['title'][:80]}"
        )

        entry["content"] = fetch_article(
            entry["item"]["url"]
        )

        if not entry["content"]:

            entry["content"] = (
                entry["item"]["title"]
                + "\n"
                + entry["item"]["description"]
            )


# ============================================================
# GEMINI TÜRKÇE BÜLTEN OLUŞTURMA
# ============================================================

def generate_newsletter(groups, selected):

    log("Gemini günlük bülteni hazırlıyor...")

    data = []

    for entry in selected:

        item = entry["item"]

        data.append({
            "ilgi_alani": entry["interest"],
            "baslik": item["title"],
            "baglanti": item["url"],
            "kaynak": item["source"],
            "tarih": item["date"],
            "kisa_aciklama": item["description"],
            "icerik": entry["content"]
        })

    prompt = f"""
Sen deneyimli bir Türkçe haber editörüsün.

Aşağıdaki haberlerden profesyonel, bilgilendirici ve kişiselleştirilmiş
bir günlük haber bülteni hazırla.

KULLANICI İLGİ ALANLARI:
{json.dumps([g["ilgi_alani"] for g in groups], ensure_ascii=False)}

SEÇİLEN HABERLER:
{json.dumps(data, ensure_ascii=False)}

KESİN KURALLAR:

1. Yalnızca sana verilen haber metinlerine dayan.
2. Bilgi, tarih, istatistik veya olay uydurma.
3. Başlıkları ve bağlantıları aynen koru.
4. Yabancı dildeki haberleri doğal ve anlaşılır Türkçeyle özetle.
5. Her ilgi alanını ayrı bir Markdown ara başlığı olarak yaz.
6. Her haber için 2-3 cümlelik özet oluştur.
7. Özetin son cümlesi mutlaka bu haberin kullanıcı için neden önemli
   olduğunu açıklasın.
8. Haberlerin önemini abartma.
9. Haber içeriğinde bulunmayan kişisel yorumlar ekleme.
10. Başlık, kaynak adı, tarih ve bağlantı bilgilerini değiştirme.
11. İçeriği olmayan ilgi alanı için tam olarak:
    Bugün yeni bir şey yok.
    yaz.
12. Haberleri yalnızca kendilerine ait ilgi alanı altında göster.
13. Her haberin bağlantısı tıklanabilir Markdown bağlantısı olsun.

FORMAT:

### İlgi Alanı

**[Haber başlığı](haber bağlantısı)** Kaynak adı · tarih

Haberin 2-3 cümlelik Türkçe özeti. Son cümle bu haberin
kullanıcı için neden önemli olduğunu açıklamalı.

Yalnızca bültenin Markdown içeriğini döndür.
Başına veya sonuna açıklama ekleme.
"""

    result, model = call_gemini(prompt)

    log(f"Bülten oluşturuldu. Kullanılan model: {model}")

    return result, model


# ============================================================
# KAYNAK DURUMU
# ============================================================

def build_source_report():

    lines = [
        "",
        "---",
        "",
        "## Kaynak durumu",
        ""
    ]

    for name, status in source_status.items():

        lines.append(f"- **{name}:** {status}")

    for error in source_errors:

        lines.append(f"- **Ek hata:** {error}")

    return "\n".join(lines)


# ============================================================
# GEMINI HATA RAPORU
# ============================================================

def build_failure_report(error):

    report = [
        "# Gemini'ye ulaşılamadı",
        "",
        f"**Tarih:** {DISPLAY_DATE}",
        "",
        "Gemini haber seçimi veya cevap işlemi başarısız oldu.",
        "",
        "## Hata mesajı",
        "",
        "```text",
        str(error)[:5000],
        "```",
        "",
        "## Toplanan başlıklar",
        ""
    ]

    for item in items[:20]:

        report.append(
            f"- [{item['title']}]({item['url']}) "
            f"({item['source']})"
        )

    report.append(build_source_report())

    return "\n".join(report)


# ============================================================
# MARKDOWN -> HTML
# ============================================================

def markdown_to_html(markdown):

    escaped = html.escape(markdown)

    escaped = re.sub(
        r"\*\*\[(.*?)\]\((https?://[^ )]+)\)\*\*",
        r'<strong><a href="\2">\1</a></strong>',
        escaped
    )

    escaped = re.sub(
        r"\[(.*?)\]\((https?://[^ )]+)\)",
        r'<a href="\2">\1</a>',
        escaped
    )

    escaped = re.sub(
        r"^### (.+)$",
        r"<h3>\1</h3>",
        escaped,
        flags=re.MULTILINE
    )

    escaped = re.sub(
        r"^## (.+)$",
        r"<h2>\1</h2>",
        escaped,
        flags=re.MULTILINE
    )

    escaped = re.sub(
        r"^---$",
        "<hr>",
        escaped,
        flags=re.MULTILINE
    )

    escaped = re.sub(
        r"(?<!\*)\*\*(.*?)\*\*(?!\*)",
        r"<strong>\1</strong>",
        escaped
    )

    escaped = escaped.replace("\n\n", "</p><p>")
    escaped = escaped.replace("\n", "<br>")

    return (
        '<html><body style="font-family:Arial,sans-serif;'
        'line-height:1.7;color:#222;max-width:850px;'
        'margin:auto;padding:20px;">'
        '<h2>Günlük Haber Bülteni</h2>'
        '<p>'
        + escaped
        + '</p></body></html>'
    )


# ============================================================
# GMAIL İLE E-POSTA GÖNDER
# ============================================================

def send_email(markdown, issue_url):

    if not GMAIL_ADDRESS or not GMAIL_APP_PASSWORD:

        log("Gmail bilgileri bulunamadı. E-posta atlanıyor.")

        return

    log("Gmail üzerinden e-posta gönderiliyor...")

    try:

        import smtplib
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText

        body = (
            markdown
            + "\n\n---\n\n"
            + f"GitHub Issue: {issue_url}"
        )

        html_body = markdown_to_html(body)

        message = MIMEMultipart("alternative")

        message["Subject"] = (
            f"Günlük Bülten - {DISPLAY_DATE}"
        )

        message["From"] = GMAIL_ADDRESS
        message["To"] = GMAIL_ADDRESS

        message.attach(
            MIMEText(body, "plain", "utf-8")
        )

        message.attach(
            MIMEText(html_body, "html", "utf-8")
        )

        with smtplib.SMTP_SSL(
            "smtp.gmail.com",
            465,
            timeout=30
        ) as server:

            server.login(
                GMAIL_ADDRESS,
                GMAIL_APP_PASSWORD
            )

            server.sendmail(
                GMAIL_ADDRESS,
                [GMAIL_ADDRESS],
                message.as_string()
            )

        log("E-posta başarıyla gönderildi.")

    except Exception as error:

        log(f"E-posta gönderilemedi: {error}")

        source_status["Gmail"] = f"HATA: {error}"


# ============================================================
# GITHUB ISSUE OLUŞTUR
# ============================================================

def create_github_issue(title, body):

    log("GitHub Issue oluşturuluyor...")

    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:

        raise RuntimeError(
            "GITHUB_TOKEN veya GITHUB_REPOSITORY eksik."
        )

    url = (
        f"https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/issues"
    )

    payload = {
        "title": title,
        "body": body,
        "assignees": [GITHUB_OWNER] if GITHUB_OWNER else []
    }

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json"
    }

    data = request_url(
        url,
        headers=headers,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        timeout=30,
        retries=2
    )

    result = json.loads(data.decode("utf-8"))

    issue_url = result.get("html_url")

    if not issue_url:
        raise RuntimeError(
            "GitHub Issue oluşturuldu ancak bağlantı alınamadı."
        )

    log(f"GitHub Issue oluşturuldu: {issue_url}")

    return issue_url


# ============================================================
# ANA İŞ AKIŞI
# ============================================================

def main():

    log("==========================================")
    log("GECE AJANI BAŞLATILDI")
    log(f"Tarih: {DISPLAY_DATE}")
    log(f"Saat: {NOW.strftime('%H:%M:%S')}")
    log("==========================================")

    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY eksik.")

    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        raise RuntimeError(
            "GitHub ortam değişkenleri eksik."
        )

    # 1. İlgi alanları

    log("İlgi alanları okunuyor...")

    interests = read_lines("ilgi_alanlari.txt")

    if not interests:
        raise RuntimeError(
            "ilgi_alanlari.txt boş veya bulunamadı."
        )

    log(f"{len(interests)} ilgi alanı bulundu.")

    # 2. Kaynaklar

    extra_sources = read_lines("kaynaklar.txt")

    # 3. Haber toplama

    collect_gazette()
    collect_ogm()
    collect_google_news(interests)
    collect_extra_rss(extra_sources)

    # 4. Önceki haberleri kontrol et

    remove_previous_items()

    # 5. Listeyi sınırla

    limit_items()

    # 6. Hiç haber yoksa

    if not items:

        log("Yeni haber bulunamadı.")

        groups = [
            {
                "ilgi_alani": interest,
                "maddeler": []
            }
            for interest in interests
        ]

        newsletter = "\n".join(
            f"### {group['ilgi_alani']}\n\n"
            "Bugün yeni bir şey yok."
            for group in groups
        )

        body = (
            f"# Günlük Bülten - {DISPLAY_DATE}\n\n"
            + newsletter
            + build_source_report()
        )

        issue_url = create_github_issue(
            f"Günlük bülten - {DISPLAY_DATE}",
            body
        )

        send_email(newsletter, issue_url)

        return

    # 7. Gemini haber seçimi

    try:

        groups, selected, selection_model = select_items(
            interests
        )

        if not selected:

            log("Gemini haber seçmedi.")

            newsletter = "\n".join(
                f"### {group['ilgi_alani']}\n\n"
                "Bugün yeni bir şey yok."
                for group in groups
            )

            body = (
                f"# Günlük Bülten - {DISPLAY_DATE}\n\n"
                + newsletter
                + "\n\n"
                + f"Seçim modeli: {selection_model}"
                + build_source_report()
            )

            issue_url = create_github_issue(
                f"Günlük bülten - {DISPLAY_DATE}",
                body
            )

            send_email(newsletter, issue_url)

            return

        # 8. Haber içeriklerini getir

        fetch_selected_articles(selected)

        # 9. Gemini ile özet oluştur

        newsletter, summary_model = generate_newsletter(
            groups,
            selected
        )

        # 10. Bültenin sonuna kaynak raporu ekle

        final_body = (
            f"# Günlük Bülten - {DISPLAY_DATE}\n\n"
            + newsletter
            + "\n\n---\n\n"
            + f"**Haber seçim modeli:** {selection_model}\n\n"
            + f"**Özetleme modeli:** {summary_model}\n\n"
            + build_source_report()
        )

        # 11. GitHub Issue aç

        issue_url = create_github_issue(
            f"Günlük bülten - {DISPLAY_DATE}",
            final_body
        )

        # 12. E-posta gönder

        send_email(final_body, issue_url)

        log("==========================================")
        log("GECE AJANI BAŞARIYLA TAMAMLANDI")
        log("==========================================")

    except Exception as error:

        log(f"Gemini veya bülten işlemi başarısız: {error}")

        report = build_failure_report(error)

        try:

            create_github_issue(
                f"Gemini'ye ulaşılamadı - {DISPLAY_DATE}",
                report
            )

        except Exception as issue_error:

            log(
                f"Hata raporu için Issue açılamadı: {issue_error}"
            )

        log("GECE AJANI HATA RAPORU İLE SONLANDI.")


if __name__ == "__main__":

    try:
        main()

    except Exception as error:

        log(f"KRİTİK HATA: {error}")
        raise
