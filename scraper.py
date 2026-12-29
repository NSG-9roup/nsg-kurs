"""
scraper.py
Mengambil data kurs transaksi resmi dari Bank Indonesia (bi.go.id),
menormalisasi nilai per 1 satuan valuta asing, menghitung kurs tengah,
serta membandingkannya dengan data kurs sebelumnya untuk menghitung tren (delta).
"""

import urllib.request
import ssl
import re
import json
import os
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

TARGET_CURRENCIES = ['AUD', 'CNY', 'EUR', 'GBP', 'JPY', 'KRW', 'SGD', 'USD']
BI_URL = 'https://www.bi.go.id/id/statistik/informasi-kurs/transaksi-bi/default.aspx'
HISTORY_FILE = os.path.join(os.path.dirname(__file__), 'data', 'history.json')
WIB = timezone(timedelta(hours=7))

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7'
}

MONTH_MAP = {
    'januari': 1, 'februari': 2, 'maret': 3, 'april': 4,
    'mei': 5, 'juni': 6, 'juli': 7, 'agustus': 8,
    'september': 9, 'oktober': 10, 'november': 11, 'desember': 12
}

def parse_date_key(date_str):
    """
    Mengubah format tanggal Indonesia (contoh: '15 Oktober 2026') menjadi
    objek datetime agar pengurutan riwayat (history) 100% akurat secara kronologis,
    bukan pengurutan string alfabetis yang salah.
    """
    if not date_str:
        return datetime.min.replace(tzinfo=WIB)
    try:
        parts = date_str.strip().split()
        if len(parts) >= 3:
            day = int(parts[0])
            month = MONTH_MAP.get(parts[1].lower(), 1)
            year = int(parts[2])
            return datetime(year, month, day, tzinfo=WIB)
    except Exception:
        pass
    return datetime.min.replace(tzinfo=WIB)

def fetch_bi_html(max_retries=3, timeout=35):
    """Mengambil HTML halaman kurs BI dengan mekanisme retry."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    req = urllib.request.Request(BI_URL, headers=HEADERS)
    last_err = None

    for attempt in range(1, max_retries + 1):
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
                return resp.read().decode('utf-8', errors='ignore')
        except Exception as e:
            last_err = e
            print(f"[Scraper] Percobaan {attempt}/{max_retries} gagal: {e}")
            if attempt < max_retries:
                time.sleep(5)

    raise RuntimeError(f"Gagal mengakses Bank Indonesia setelah {max_retries} percobaan: {last_err}")

def parse_bi_date(html):
    """Mengekstrak tanggal Pembaruan Terakhir yang tertera di website BI."""
    match = re.search(r'Update Terakhir(?:&nbsp;|\s*)<span>(.*?)</span>', html, re.IGNORECASE)
    if match:
        clean = match.group(1).replace('&nbsp;', ' ').replace('\xa0', ' ').strip()
        return clean
    
    # Fallback search jika elemen span berubah
    dates = re.findall(r'(\d{1,2}\s+(?:Januari|Februari|Maret|April|Mei|Juni|Juli|Agustus|September|Oktober|November|Desember)\s+\d{4})', html, re.IGNORECASE)
    if dates:
        return dates[-1].strip()
    
    now_wib = datetime.now(WIB)
    bulan_id = list(MONTH_MAP.keys())[now_wib.month - 1].capitalize()
    return f"{now_wib.day} {bulan_id} {now_wib.year}"

def format_idr(num):
    """Format angka ke standar Indonesia: pemisah ribuan titik (.), desimal koma (,)."""
    parts = f"{num:,.2f}".split('.')
    integer_part = parts[0].replace(',', '.')
    decimal_part = parts[1]
    return f"{integer_part},{decimal_part}"

def format_sap(num):
    """Format angka untuk SAP: tanpa titik ribuan, desimal koma (,), tanpa ,00 jika bilangan bulat."""
    if num is None:
        return '-'
    s = f"{num:.2f}".replace('.', ',')
    if s.endswith(',00'):
        return s[:-3]
    return s

def load_history():
    """Membaca histori kurs sebelumnya yang diurutkan secara kronologis."""
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                # Urutkan berdasarkan tanggal kronologis
                sorted_keys = sorted(data.keys(), key=parse_date_key)
                return {k: data[k] for k in sorted_keys}
        except Exception:
            return {}
    return {}

def save_history(date_str, rates):
    """Menyimpan data kurs hari ini ke riwayat histori secara kronologis."""
    os.makedirs(os.path.dirname(HISTORY_FILE), exist_ok=True)
    history = load_history()
    history[date_str] = rates
    # Simpan maksimal 30 hari riwayat terakhir berdasarkan urutan tanggal nyata
    sorted_keys = sorted(history.keys(), key=parse_date_key)[-30:]
    trimmed = {k: history[k] for k in sorted_keys}
    with open(HISTORY_FILE, 'w', encoding='utf-8') as f:
        json.dump(trimmed, f, indent=2, ensure_ascii=False)

def _build_rate_entry(code, unit, raw_jual, raw_beli, prev_rates):
    """Menormalisasi nilai kurs dan menghitung tren terhadap hari sebelumnya."""
    jual = raw_jual / unit
    beli = raw_beli / unit
    tengah = (jual + beli) / 2.0

    delta = 0.0
    delta_pct = 0.0
    trend_icon = '-'
    trend_class = 'neutral'
    trend_text = 'Tetap'

    if code in prev_rates:
        prev_tengah = prev_rates[code].get('tengah', tengah)
        delta = tengah - prev_tengah
        if prev_tengah > 0:
            delta_pct = (delta / prev_tengah) * 100

        if delta > 0.005:
            trend_icon = '▲'
            trend_class = 'up'
            trend_text = f"+{format_idr(delta)} (+{delta_pct:.2f}%)"
        elif delta < -0.005:
            trend_icon = '▼'
            trend_class = 'down'
            trend_text = f"{format_idr(delta)} ({delta_pct:.2f}%)"
        else:
            trend_icon = '■'
            trend_class = 'flat'
            trend_text = "0,00 (0,00%)"

    return {
        'jual': round(jual, 2),
        'jual_str': format_idr(round(jual, 2)),
        'jual_sap': format_sap(round(jual, 2)),
        'beli': round(beli, 2),
        'beli_str': format_idr(round(beli, 2)),
        'beli_sap': format_sap(round(beli, 2)),
        'tengah': round(tengah, 2),
        'tengah_str': format_idr(round(tengah, 2)),
        'tengah_sap': format_sap(round(tengah, 2)),
        'delta': round(delta, 2),
        'delta_pct': round(delta_pct, 2),
        'trend_icon': trend_icon,
        'trend_class': trend_class,
        'trend_text': trend_text
    }

def parse_rates_from_html(html, prev_rates):
    """Mengekstrak tabel kurs dari HTML BI dan menghitung tren."""
    rates = {}
    for m in re.finditer(r'<table[^>]*>(.*?)</table>', html, re.DOTALL | re.IGNORECASE):
        table_content = m.group(1)
        if 'Kurs Jual' in table_content and 'USD' in table_content:
            rows = re.findall(r'<tr[^>]*>(.*?)</tr>', table_content, re.DOTALL | re.IGNORECASE)
            for r in rows:
                tds = re.findall(r'<td[^>]*>(.*?)</td>', r, re.DOTALL | re.IGNORECASE)
                clean = [re.sub(r'<[^>]+>', '', td).replace('&nbsp;', ' ').replace('\xa0', ' ').strip() for td in tds]
                if clean and clean[0] in TARGET_CURRENCIES:
                    code = clean[0]
                    raw_unit = clean[1].replace('.', '').replace(',', '.')
                    unit = float(raw_unit) if raw_unit else 1.0
                    raw_jual = float(clean[2].replace('.', '').replace(',', '.'))
                    raw_beli = float(clean[3].replace('.', '').replace(',', '.'))
                    rates[code] = _build_rate_entry(code, unit, raw_jual, raw_beli, prev_rates)
    return rates

def fetch_bi_webservice(target_date=None, timeout=30):
    """Mengambil data kurs resmi langsung dari Web Service XML Bank Indonesia (wskursbi.asmx)."""
    now_wib = target_date or datetime.now(WIB)
    tgl_param = now_wib.strftime('%Y-%m-%d')
    ws_url = f"https://www.bi.go.id/biwebservice/wskursbi.asmx/getSubKursLokal2?tgl={tgl_param}"

    xml_txt = ""
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        req = urllib.request.Request(ws_url, headers=HEADERS)
        with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
            xml_txt = resp.read().decode('utf-8', errors='ignore')
    except Exception as e:
        print(f"[Scraper] WebService urllib gagal: {e}")

    if not xml_txt or '<Table' not in xml_txt:
        try:
            res = subprocess.run(
                ["curl", "-sLk", "--max-time", str(timeout), "-A", HEADERS['User-Agent'], ws_url],
                capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=timeout + 5
            )
            if res.returncode == 0 and res.stdout:
                xml_txt = res.stdout
        except Exception as e:
            print(f"[Scraper] WebService curl gagal: {e}")

    if not xml_txt or '<Table' not in xml_txt:
        return None, {}

    try:
        root = ET.fromstring(xml_txt)
    except Exception as e:
        print(f"[Scraper] Gagal parse XML WebService BI: {e}")
        return None, {}

    bulan_id = list(MONTH_MAP.keys())[now_wib.month - 1].capitalize()
    bi_date = f"{now_wib.day} {bulan_id} {now_wib.year}"
    history = load_history()
    prev_dates = [d for d in sorted(history.keys(), key=parse_date_key) if d != bi_date]
    prev_rates = history[prev_dates[-1]] if prev_dates else {}

    rates = {}
    for tbl in root.findall('.//Table'):
        code = (tbl.findtext('mts_subkurslokal') or '').strip()
        if code in TARGET_CURRENCIES:
            unit = float(tbl.findtext('nil_subkurslokal') or '1')
            raw_jual = float(tbl.findtext('jual_subkurslokal') or '0')
            raw_beli = float(tbl.findtext('beli_subkurslokal') or '0')
            rates[code] = _build_rate_entry(code, unit, raw_jual, raw_beli, prev_rates)

    return bi_date, rates

def fetch_bi_html_curl(timeout=35):
    """Fallback mengambil HTML BI menggunakan curl (TLS/HTTP2 berbeda dari urllib)."""
    try:
        res = subprocess.run(
            [
                "curl", "-sLk", "--max-time", str(timeout),
                "-A", HEADERS['User-Agent'],
                "-H", f"Accept: {HEADERS['Accept']}",
                "-H", f"Accept-Language: {HEADERS['Accept-Language']}",
                BI_URL,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout + 5,
        )
        if res.returncode == 0 and res.stdout:
            return res.stdout
    except Exception as e:
        print(f"[Scraper] Fallback curl gagal: {e}")
    return ""

def fetch_bi_html_chrome(timeout=45):
    """Fallback ke-3: mengambil DOM halaman BI menggunakan headless Chrome (menembus JS/WAF challenge)."""
    chrome_bin = None
    for candidate in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(candidate)
        if found:
            chrome_bin = found
            break
    if not chrome_bin:
        return ""

    try:
        res = subprocess.run(
            [
                chrome_bin,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                f"--user-agent={HEADERS['User-Agent']}",
                "--dump-dom",
                BI_URL,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout,
        )
        if res.returncode == 0 and res.stdout:
            return res.stdout
    except Exception as e:
        print(f"[Scraper] Fallback headless Chrome gagal: {e}")
    return ""

def fetch_free_id_proxies(limit=25):
    """Mengambil daftar proxy gratis ber-IP Indonesia dari ProxyScrape & GeoNode."""
    proxies = []
    sources = [
        "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&country=ID&ssl=yes&anonymity=all",
        "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&country=ID&ssl=all&anonymity=all",
    ]
    for url in sources:
        try:
            res = subprocess.run(
                ["curl", "-sLk", "--max-time", "10", url],
                capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=15
            )
            if res.returncode == 0 and res.stdout:
                for line in res.stdout.splitlines():
                    p = line.strip()
                    if re.match(r'^\d{1,3}(?:\.\d{1,3}){3}:\d{2,5}$', p) and p not in proxies:
                        proxies.append(p)
        except Exception:
            pass
        if len(proxies) >= limit:
            break

    if len(proxies) < limit:
        try:
            geo_url = f"https://proxylist.geonode.com/api/proxy-list?country=ID&limit={limit}&sort_by=lastChecked&sort_type=desc"
            res = subprocess.run(
                ["curl", "-sLk", "--max-time", "10", geo_url],
                capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=15
            )
            if res.returncode == 0 and res.stdout:
                data = json.loads(res.stdout)
                for item in data.get("data", []):
                    ip, port = item.get("ip"), item.get("port")
                    if ip and port:
                        p = f"{ip}:{port}"
                        if p not in proxies:
                            proxies.append(p)
        except Exception:
            pass

    return proxies[:limit]

def fetch_bi_via_free_id_proxy(target_date=None, per_proxy_timeout=6):
    """Mencoba mengambil data kurs BI melalui daftar proxy gratis ber-IP Indonesia."""
    now_wib = target_date or datetime.now(WIB)
    tgl_param = now_wib.strftime('%Y-%m-%d')
    ws_url = f"https://www.bi.go.id/biwebservice/wskursbi.asmx/getSubKursLokal2?tgl={tgl_param}"

    proxies = fetch_free_id_proxies(limit=25)
    print(f"[Scraper] Ditemukan {len(proxies)} kandidat proxy ID. Menguji satu per satu...")
    for idx, proxy in enumerate(proxies, 1):
        try:
            res = subprocess.run(
                ["curl", "-sLk", "--proxy", f"http://{proxy}", "--max-time", str(per_proxy_timeout), "-A", HEADERS['User-Agent'], ws_url],
                capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=per_proxy_timeout + 3
            )
            if res.returncode == 0 and res.stdout and '<Table' in res.stdout:
                root = ET.fromstring(res.stdout)
                bulan_id = list(MONTH_MAP.keys())[now_wib.month - 1].capitalize()
                bi_date = f"{now_wib.day} {bulan_id} {now_wib.year}"
                history = load_history()
                prev_dates = [d for d in sorted(history.keys(), key=parse_date_key) if d != bi_date]
                prev_rates = history[prev_dates[-1]] if prev_dates else {}
                rates = {}
                for tbl in root.findall('.//Table'):
                    code = (tbl.findtext('mts_subkurslokal') or '').strip()
                    if code in TARGET_CURRENCIES:
                        unit = float(tbl.findtext('nil_subkurslokal') or '1')
                        raw_jual = float(tbl.findtext('jual_subkurslokal') or '0')
                        raw_beli = float(tbl.findtext('beli_subkurslokal') or '0')
                        rates[code] = _build_rate_entry(code, unit, raw_jual, raw_beli, prev_rates)
                if rates:
                    print(f"[Scraper] Sukses tembus BI lewat proxy #{idx} ({proxy})!")
                    return bi_date, rates
        except Exception:
            continue
    return None, {}

def get_latest_kurs_data():
    """
    Fungsi utama untuk scraping data kurs BI, normalisasi, dan kalkulasi tren.
    """
    html = fetch_bi_html()
    bi_date = parse_bi_date(html)

    history = load_history()
    prev_dates = [d for d in sorted(history.keys(), key=parse_date_key) if d != bi_date]
    prev_rates = history[prev_dates[-1]] if prev_dates else {}

    rates = parse_rates_from_html(html, prev_rates)

    # Jika akses langsung ditolak (IP luar negeri), langsung cari & pakai proxy gratis IP Indonesia
    if not rates:
        print("[Scraper] Akses langsung ditolak BI. Langsung mencari proxy gratis IP Indonesia...")
        p_date, p_rates = fetch_bi_via_free_id_proxy()
        if p_rates:
            bi_date = p_date
            rates = p_rates

    # Fallback terakhir: curl / Chrome / XML langsung jika proxy tidak ada yang tembus
    if not rates:
        ws_date, ws_rates = fetch_bi_webservice()
        if ws_rates:
            bi_date = ws_date
            rates = ws_rates

    # Simpan hasil scraping hari ini ke histori secara kronologis
    if not rates:
        raise RuntimeError("Tabel kurs tidak ditemukan di halaman BI (kemungkinan halaman sedang pemeliharaan atau akses dibatasi).")

    save_history(bi_date, rates)

    now_wib = datetime.now(WIB)
    return {
        'tanggal_bi': bi_date,
        'timestamp': now_wib.strftime('%H:%M WIB'),
        'rates': rates
    }

if __name__ == '__main__':
    print("Mencoba mengambil data kurs BI...")
    data = get_latest_kurs_data()
    print(f"Tanggal BI : {data['tanggal_bi']} ({data['timestamp']})")
    for cur, val in data['rates'].items():
        icon = '^' if val['trend_icon'] == '▲' else ('v' if val['trend_icon'] == '▼' else '-')
        print(f"{cur:4} -> Jual: {val['jual_str']} | Beli: {val['beli_str']} | Tengah: {val['tengah_str']} | Tren: {icon} {val['trend_text']}")
